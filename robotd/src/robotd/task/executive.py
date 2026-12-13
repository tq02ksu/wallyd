"""Task Executive（M0）。

端口/协作方：

- ``EventKernel``：``commit`` 负责原子提交，``read`` 负责持锁只读；
- ``ResourceArbiter``：准入 ``base_motion`` 与 soft 能力；
- ``BoardPort``：暂停前先下发板侧 stop（顺序不能反）；
- ``SystemAnnouncer``：暂停到期时的固定模板播报；
- ``TaskCompletionPort``：本类实现它，音频会话结束时由音频层回调。

所有写方法都在 ``self._lock`` 内完成「读-判定-提交」，因此暂停到期与恢复
不会交错出「刚恢复又被过期回调取消」的结果。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Mapping

from ..core.errors import ErrorCode, RobotdError
from ..core.kernel import EventKernel
from ..core.state import RobotStateStore
from ..core.types import ActionEpisode, Exclusivity, RobotTask, TaskError, TaskResult, TaskState
from ..interfaces.ports import BoardPort, Clock, MotionEpisodePort, SystemAnnouncer
from ..motion.arbiter import ResourceArbiter
from ..motion.guard import MotionStartGate, MoveDistanceIntent, RotateIntent, RuntimeGuard

log = logging.getLogger("robotd.task")

#: 动作被中止但仍是「打断」而非内部故障的原因：任务按 cancelled 收尾，结果
#: lifecycle 记 interrupted，保留事件里的稳定原因码。
_MOTION_ABORT_CANCELLED = frozenset({"stop", "board_abort"})

#: 动作中止里属于明确失败的原因 → 稳定错误码与公开说明。``motion.done`` 永远
#: 不在这里：动作结束不是物理到位，也不是失败。
_MOTION_ABORT_FAILURES: dict[str, tuple[ErrorCode, str]] = {
    "timeout": (ErrorCode.TIMEOUT, "动作超时中止"),
    "link_lost": (ErrorCode.LINK, "板侧链路丢失，动作中止"),
    "fault": (ErrorCode.BOARD, "板侧报告动作故障"),
    "internal": (ErrorCode.INTERNAL, "内部故障中止动作"),
}


#: ``task.failed.reason`` 的契约枚举是 board_reset/timeout/lost_link/device_fault/
#: internal/unspecified。内部原因（音频桥退出、音频不可用、动作中止原因等）必须
#: 先映射再进事件；原始原因只保留在 TaskResult/ActionEpisode。机器可读版本见
#: ``TaskResult.x-task-result-policy.event_reason_mapping``。
_EVENT_FAILED_REASON_MAP: dict[str, str] = {
    "board_reset": "board_reset",
    "timeout": "timeout",
    "link_lost": "lost_link",
    "device_lost": "lost_link",
    "fault": "device_fault",
    "device_fault": "device_fault",
    "internal": "internal",
    "internal_error": "internal",
    "bridge_exit": "internal",
    "engine_error": "internal",
    "audio_unavailable": "internal",
    "shutdown": "internal",
    "unspecified": "unspecified",
}
_EVENT_FAILED_REASON_FALLBACK = "unspecified"

#: ``task.cancelled.reason`` 的契约枚举是 requested/stop/preempted/deadline/
#: pause_timeout。安全停止 cause、动作中止原因与音频取消都先映射到稳定码。
_EVENT_CANCELLED_REASON_MAP: dict[str, str] = {
    "requested": "requested",
    "user_cancel": "requested",
    "cancelled": "requested",
    "task_cancel": "requested",
    "stop": "stop",
    "user_stop_api": "stop",
    "user_voice": "stop",
    "obstacle": "stop",
    "watchdog_timeout": "stop",
    "param_out_of_range": "stop",
    "observation_stale": "stop",
    "device_lost": "stop",
    "bridge_exit": "stop",
    "internal_error": "stop",
    "board_abort": "stop",
    "board_reset": "stop",
    "preempted": "preempted",
    "interrupted": "preempted",
    "deadline": "deadline",
    "pause_timeout": "pause_timeout",
}
_EVENT_CANCELLED_REASON_FALLBACK = "requested"

#: ``RobotTask.state=cancelled`` 不等于 ``TaskResult.lifecycle=cancelled``：
#: 安全停止/抢占/动作中止让任务以 cancelled 状态收尾，但生命周期结论是
#: interrupted（ADR-0014）。机器可读版本见
#: ``TaskResult.x-task-result-policy.cancelled_state_lifecycle``。
_INTERRUPTED_CANCELLED_REASONS = frozenset(
    {
        "user_stop_api",
        "user_voice",
        "obstacle",
        "watchdog_timeout",
        "param_out_of_range",
        "observation_stale",
        "device_lost",
        "bridge_exit",
        "internal_error",
        "board_reset",
        "stop",
        "board_abort",
        "preempted",
        "interrupted",
    }
)


def _event_reason(state: TaskState, reason: str | None) -> str | None:
    """内部原因 → ``task.*`` 事件的契约稳定码。"""
    if state is TaskState.FAILED:
        return _EVENT_FAILED_REASON_MAP.get(reason or "", _EVENT_FAILED_REASON_FALLBACK)
    if state is TaskState.CANCELLED:
        return _EVENT_CANCELLED_REASON_MAP.get(reason or "", _EVENT_CANCELLED_REASON_FALLBACK)
    return None


def _lifecycle_for(state: TaskState, reason: str | None) -> str:
    """终态 + 原始原因 → ``TaskResult.lifecycle``。"""
    if state is TaskState.CANCELLED and (reason or "") in _INTERRUPTED_CANCELLED_REASONS:
        return "interrupted"
    return state.value


def _motion_start_error(exc: BaseException) -> TaskError:
    """设备启动异常 → TaskResult.error（保留原始码与可读消息）。"""
    if isinstance(exc, RobotdError):
        return TaskError(exc.code.value, exc.message, dict(exc.details))
    return TaskError(ErrorCode.INTERNAL.value, f"运动启动失败：{exc}")


def _motion_start_reason(error: TaskError) -> str:
    """设备启动失败 → ``task.failed.reason`` 的稳定内部原因（发事件前再映射）。"""
    return {
        ErrorCode.LINK.value: "link_lost",
        ErrorCode.TIMEOUT.value: "timeout",
        ErrorCode.BOARD.value: "device_fault",
        ErrorCode.UNAVAILABLE.value: "device_fault",
    }.get(error.code, "internal")


def _timer_schedule(delay_ms: int, fn: Callable[[], None]) -> threading.Timer:
    """一次性定时（不是轮询）。daemon 线程，进程退出不阻塞。"""
    timer = threading.Timer(max(0, int(delay_ms)) / 1000.0, fn)
    timer.daemon = True
    timer.start()
    return timer


class TaskExecutive:
    """RobotTask 生命周期的唯一决策者。"""

    def __init__(
        self,
        kernel: EventKernel,
        arbiter: ResourceArbiter,
        *,
        clock: Clock,
        board: Callable[[], BoardPort | None],
        motion: Callable[[], MotionEpisodePort | None] | None = None,
        guard: RuntimeGuard | None = None,
        pause_max_seconds: float = 120.0,
        schedule: Callable[[int, Callable[[], None]], Any] | None = None,
        announcer: SystemAnnouncer | None = None,
        device_error: Callable[[], str | None] | None = None,
    ) -> None:
        self._kernel = kernel
        self._arbiter = arbiter
        self._guard = guard or RuntimeGuard()
        self._clock = clock
        self._board = board
        self._motion = motion
        self._pause_max_seconds = float(pause_max_seconds)
        self._schedule = schedule or _timer_schedule
        self._announcer = announcer
        self._device_error = device_error or (lambda: None)
        self._lock = threading.RLock()
        #: 每次受理的运动启动许可：task_id → gate。终态/安全停止后撤销。
        self._start_gates: dict[str, MotionStartGate] = {}
        #: 正在进行的 Safety Stop 深度。>0 时拒绝新的运动受理（409/E_STATE），
        #: 停止完成后归零；这不是永久 latch，新任务仍可按规则受理。
        self._safety_stop_depth = 0
        #: 暂停到期调度：task_id → (token, timer)。token 让旧定时器不会误伤重新暂停的任务。
        self._pause_lock = threading.Lock()
        self._pause_timers: dict[str, tuple[int, Any]] = {}
        self._pause_token_seq = 0
        #: 进程内幂等键：key → (参数签名, task_id)。不持久化（契约 D2）。
        self._idempotency: dict[str, tuple[dict[str, Any], str]] = {}

    # ------------------------------------------------------------ 读
    def get(self, task_id: str) -> RobotTask:
        return self._kernel.read(lambda state: self._require(state, task_id))

    def list(self) -> list[RobotTask]:
        return self._kernel.read(lambda state: list(state.tasks.values()))

    def public(self, task_id: str) -> dict[str, Any]:
        """公开 Task 投影：权威记录 + 同一次读取里的 ActionEpisode / TaskResult。"""
        return self._kernel.read(lambda state: self._task_public(state, self._require(state, task_id)))

    def public_list(self) -> list[dict[str, Any]]:
        return self._kernel.read(
            lambda state: [self._task_public(state, task) for task in state.tasks.values()]
        )

    @staticmethod
    def _task_public(state: RobotStateStore, task: RobotTask) -> dict[str, Any]:
        return task.to_public(state.episodes.get(task.episode_id))

    # ------------------------------------------------------------ 受理
    def submit(
        self,
        capability: str,
        exclusivity: Exclusivity,
        *,
        action: str | None = None,
    ) -> RobotTask:
        """受理任务：准入 + 建任务/动作回合 + ``task.started``，一次原子提交。

        ``capability`` 是公开能力名（与 operationId 对应），``action`` 是这个任务
        实际执行的动作名；不传时沿用 capability（语音等既有任务）。
        """
        created: list[RobotTask] = []
        episode_action = action or capability

        def plan(state: RobotStateStore) -> dict[str, Any]:
            state.next_task_seq += 1
            task_id = f"t-{state.next_task_seq:04d}"
            task = RobotTask(
                task_id=task_id,
                capability=capability,
                exclusivity=exclusivity,
                state=TaskState.RUNNING,
                episode_id=f"e-{task_id}",
            )
            self._arbiter.admit(state, task)
            state.tasks[task_id] = task
            state.episodes[task.episode_id] = ActionEpisode(
                episode_id=task.episode_id,
                task_id=task_id,
                action=episode_action,
            )
            state.project_tasks()
            created.append(task)
            return {
                "task_id": task_id,
                "episode_id": task.episode_id,
                "capability": capability,
                "exclusivity": exclusivity.value,
                "state": task.state.value,
                "progress": task.progress,
            }

        with self._lock:
            if exclusivity is Exclusivity.MOTION and self._safety_stop_depth:
                # Safety Stop 对**所有**运动受理生效，不只 move_distance。
                raise RobotdError(
                    ErrorCode.STATE,
                    "安全停止进行中，暂不受理新的运动任务",
                    {"safety_stop": True},
                )
            self._kernel.commit("task.started", plan)
            return created[0]

    def submit_move_distance(
        self,
        distance_m: float,
        speed_mps: float | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> RobotTask:
        """``submitTask(move_distance)``：受理即建 RobotTask + ActionEpisode。

        只负责受理与记录；动作由注入的 Motion 端口驱动（fake 或串口 Device
        Adapter）。同一进程内的
        ``Idempotency-Key`` 与相同参数返回同一个 ``task_id``，参数不同返回
        ``409/E_STATE``；参数相等性包含 ``distance_m`` 与显式 ``speed_mps``。

        GH-87：Guard 检查与 ``task.started``/``base_motion`` 准入、gate 创建都在
        同一把任务锁内；**首次 ``motion.start`` 在锁外**。因此设备写入阻塞时，
        取消/安全停止仍能拿到任务锁提交终态，并撤销 gate；被阻塞的启动随后不会
        落帧（lock-scoped ``start_if_running``）。
        """
        signature: dict[str, Any] = {
            "action": "move_distance",
            "distance_m": float(distance_m),
            "speed_mps": None if speed_mps is None else float(speed_mps),
        }
        with self._lock:
            if idempotency_key:
                previous = self._idempotency.get(idempotency_key)
                if previous is not None:
                    previous_signature, task_id = previous
                    if previous_signature != signature:
                        raise RobotdError(
                            ErrorCode.STATE,
                            "同一 Idempotency-Key 的参数不一致",
                            {"idempotency_key": idempotency_key},
                        )
                    # 幂等重放：任务可能仍在 running，但动作已经启动过，不能再次 start。
                    return self.get(task_id)
            if self._safety_stop_depth:
                # Safety Stop 是受理屏障：停止快照之后到达的新运动意图也不再启动，
                # 避免「stop 已返回、另一个线程的新任务却刚开始跑」的竞态。
                raise RobotdError(
                    ErrorCode.STATE,
                    "安全停止进行中，暂不受理新的运动任务",
                    {"safety_stop": True},
                )
            intent = MoveDistanceIntent(distance_m=signature["distance_m"], speed_mps=signature["speed_mps"])
            self._guard.check_intent(intent)
            motion = self._motion_port()
            if motion is None:
                reason = self._device_error()
                details: dict[str, Any] = {"capability": "task.submit"}
                if reason:
                    details["device_error"] = reason
                raise RobotdError(
                    ErrorCode.UNAVAILABLE,
                    "move_distance 没有可用的 Motion 适配"
                    + (f"：{reason}" if reason else "（仅 --sim 有 fake Motion）"),
                    details,
                )
            # 链路/设备状态在执行边界判定；失败时 commit 还没发生，零任务、零帧。
            self._kernel.read(self._guard.check_execution)
            # 设备侧换算校验（例如 steps_per_m 缺失 / 距离小于一步）必须在建任务前。
            validate = getattr(motion, "validate_move", None)
            if callable(validate):
                validate(distance_m=signature["distance_m"], speed_mps=signature["speed_mps"])
            task = self.submit("task_submit", Exclusivity.MOTION, action="move_distance")
            if idempotency_key:
                self._idempotency[idempotency_key] = (signature, task.task_id)
            # gate 与受理在同一临界区创建：停止只能看到「已受理且可撤销」或
            # 「还没受理」两种状态，不会留下无法撤销的裸启动。
            gate = self._guard.issue_start_gate(task, is_live=self._live_predicate(task.task_id))
            self._start_gates[task.task_id] = gate

        # 锁外启动：设备写入阻塞不会占住任务锁，取消/安全停止因此不会被饿死。
        return self._launch_motion(
            task,
            gate,
            lambda active_gate: motion.start(
                task_id=task.task_id,
                episode_id=task.episode_id,
                action="move_distance",
                distance_m=signature["distance_m"],
                speed_mps=signature["speed_mps"],
                start_gate=active_gate,
            ),
        )

    def submit_rotate(self, angle_rad: float) -> RobotTask:
        """Typed rotate：受理即建 RobotTask + ActionEpisode(action=rotate)。

        ``angle_rad`` 有符号：正=左转（theta 逆时针为正），负=右转。旋转走与
        ``move_distance`` 相同的 Guard / ``base_motion`` 仲裁 / gate / 终态分账；
        它没有公开 HTTP 形态，只由 robotd 本地语音动作面产生。板侧 ``rotate`` op
        的步数换算在 Motion 端口内完成；真实转动方向与到位仍归真机验收（#113）。
        """
        with self._lock:
            if self._safety_stop_depth:
                raise RobotdError(
                    ErrorCode.STATE,
                    "安全停止进行中，暂不受理新的运动任务",
                    {"safety_stop": True},
                )
            intent = RotateIntent(angle_rad=float(angle_rad))
            self._guard.check_intent(intent)
            motion = self._motion_port()
            if motion is None:
                reason = self._device_error()
                details: dict[str, Any] = {"capability": "task.submit", "action": "rotate"}
                if reason:
                    details["device_error"] = reason
                raise RobotdError(
                    ErrorCode.UNAVAILABLE,
                    "rotate 没有可用的 Motion 适配"
                    + (f"：{reason}" if reason else "（仅 --sim 有 fake Motion）"),
                    details,
                )
            # 链路/设备/换算校验都在建任务之前；失败时零任务、零帧。
            self._kernel.read(self._guard.check_execution)
            validate = getattr(motion, "validate_rotate", None)
            if callable(validate):
                validate(angle_rad=intent.angle_rad)
            task = self.submit("task_submit", Exclusivity.MOTION, action="rotate")
            gate = self._guard.issue_start_gate(task, is_live=self._live_predicate(task.task_id))
            self._start_gates[task.task_id] = gate
        return self._launch_motion(
            task,
            gate,
            lambda active_gate: motion.start_rotate(
                task_id=task.task_id,
                episode_id=task.episode_id,
                angle_rad=intent.angle_rad,
                start_gate=active_gate,
            ),
        )

    def _launch_motion(
        self,
        task: RobotTask,
        gate: MotionStartGate,
        start: Callable[[MotionStartGate], None],
    ) -> RobotTask:
        """在任务锁外启动一次已受理的运动；设备失败落明确终态。"""
        if not gate.revoked:
            try:
                start(gate)
            except Exception as exc:  # noqa: BLE001 - 设备启动失败必须落明确终态
                current = self.get(task.task_id)
                if current.terminal:
                    # 并发的 stop/cancel 已经赢得终态：保留第一个终态，不覆盖。
                    return current
                error = _motion_start_error(exc)
                reason = _motion_start_reason(error)
                self.finish(task.task_id, TaskState.FAILED, error=error, reason=reason)
                if isinstance(exc, RobotdError):
                    raise
                raise RobotdError(ErrorCode.INTERNAL, f"运动启动失败：{exc}") from exc
        # 读回权威记录：start 期间可能已被取消/安全停止终结。
        return self.get(task.task_id)

    # ------------------------------------------------------------ 进度
    def set_progress(self, task_id: str, progress: float, **extra: Any) -> None:
        with self._lock:

            def plan(state: RobotStateStore) -> dict[str, Any] | None:
                task = self._require(state, task_id)
                if task.terminal:
                    # 终态不可回转：晚到的进度事件不得把已完成任务改回 running/progress
                    return None
                task.progress = max(0.0, min(1.0, float(progress)))
                payload: dict[str, Any] = {
                    "task_id": task_id,
                    "episode_id": task.episode_id,
                    "state": task.state.value,
                    "progress": task.progress,
                }
                payload.update(extra)
                return payload

            self._kernel.commit("task.progress", plan)

    # ------------------------------------------------------------ 动作事实消费
    def handle_motion_event(self, event_type: str, payload: Mapping[str, Any]) -> RobotTask | None:
        """消费 Motion 端口的 ``motion.done`` / ``motion.aborted``。

        事件本身只表达动作回合事实（内核里 ``no_state``），终态由这里在**一次**
        提交里完成：先收尾 ActionEpisode，再推进 RobotTask 终态，最后投影
        RobotState 并分配 ``event_seq``。已终态、非 running 或 episode 不匹配的
        晚到事实直接忽略，不消耗序号、不发第二个终态事件。
        """
        if event_type == "motion.done":
            return self._finish_from_motion(payload, aborted=False)
        if event_type == "motion.aborted":
            return self._finish_from_motion(payload, aborted=True)
        raise ValueError(f"不是动作事实事件：{event_type!r}")

    def _finish_from_motion(self, payload: Mapping[str, Any], *, aborted: bool) -> RobotTask | None:
        task_id = payload.get("task_id")
        episode_id = payload.get("episode_id")
        if not isinstance(task_id, str) or not isinstance(episode_id, str):
            log.warning("动作事实缺少 task_id/episode_id，忽略：%r", payload)
            return None

        if aborted:
            state, result = self._abort_outcome(payload)
        else:
            state = TaskState.COMPLETED
            result = TaskResult(lifecycle="completed", goal_achieved=None, evidence="board_reported")

        # 事件名用函数内字面量表：事件登记表门禁按源码枚举，变量无法被它看见。
        event_map = {
            TaskState.COMPLETED: "task.completed",
            TaskState.FAILED: "task.failed",
            TaskState.CANCELLED: "task.cancelled",
        }

        with self._lock:
            finished: list[RobotTask] = []

            def plan(staged: RobotStateStore) -> dict[str, Any] | None:
                task = staged.tasks.get(task_id)
                if task is None:
                    return None
                # first_terminal_wins + 只收尾 running：paused 不能被 motion.done 完成。
                if task.terminal or task.state is not TaskState.RUNNING:
                    return None
                if task.episode_id != episode_id:
                    return None
                episode = staged.episodes.get(task.episode_id)
                if episode is None or not episode.open:
                    return None
                task.state = state
                task.finished_at = self._clock.now_ms()
                task.progress = 1.0 if state is TaskState.COMPLETED else task.progress
                task.result = result
                task.error = result.error
                task.reason = result.reason
                task.pause_expires_at = None
                task._paused_at_mono_ns = None
                # ActionEpisode 的 outcome 与 lifecycle 同源：动作「为什么结束」。
                episode.close(result.lifecycle, result.reason)
                self._arbiter.release(staged, task)
                staged.project_tasks()
                finished.append(task)
                # 事件 reason 在 _finish_payload 里映射成 task.* 契约的稳定码。
                return self._finish_payload(
                    task,
                    state,
                    error=result.error,
                    reason=result.reason,
                )

            self._kernel.commit(event_map[state], plan)
            self._discard_motion_episode(task_id)
            return finished[0] if finished else None

    @staticmethod
    def _abort_outcome(payload: Mapping[str, Any]) -> tuple[TaskState, TaskResult]:
        """``motion.aborted`` → 明确终态。未知原因按内部故障失败，绝不假成功。"""
        reason = str(payload.get("reason") or "internal")
        raw_evidence = payload.get("evidence")
        evidence = raw_evidence if raw_evidence in {"board_reported", "unknown"} else "unknown"
        if reason in _MOTION_ABORT_CANCELLED:
            return TaskState.CANCELLED, TaskExecutive._default_result(
                TaskState.CANCELLED, error=None, reason=reason, evidence=evidence
            )
        code, message = _MOTION_ABORT_FAILURES.get(reason, (ErrorCode.INTERNAL, "未知的动作中止原因"))
        error = TaskError(code.value, message, {"motion_reason": reason})
        return TaskState.FAILED, TaskExecutive._default_result(
            TaskState.FAILED, error=error, reason=reason, evidence=evidence
        )

    # ------------------------------------------------------------ 私有
    def _link_ready(self) -> bool:
        return self._kernel.read(lambda state: state.link_ready)

    @staticmethod
    def _require(state: RobotStateStore, task_id: str) -> RobotTask:
        task = state.tasks.get(task_id)
        if task is None:
            raise RobotdError(ErrorCode.NO_TASK, f"无此任务 {task_id}")
        return task

    def _motion_port(self) -> MotionEpisodePort | None:
        return self._motion() if self._motion is not None else None

    def _live_predicate(self, task_id: str) -> Callable[[], bool]:
        """gate 的 ``is_live``：任务仍 running 且链路仍 ready（持锁读权威状态）。"""

        def is_live() -> bool:
            def read(state: RobotStateStore) -> bool:
                task = state.tasks.get(task_id)
                return bool(state.link_ready and task is not None and task.state is TaskState.RUNNING)

            return self._kernel.read(read)

        return is_live

    def begin_safety_stop(self) -> None:
        """Safety Stop 优先于普通任务与资源仲裁：开启停止作用域。

        递增 epoch（旧启动立即失效）、撤销所有 gate，并让新的运动受理在看到
        ``_safety_stop_depth > 0`` 时返回 ``409/E_STATE``。只改进程内治理状态，
        不改任务、不消耗 ``event_seq``；真正的终态仍由调用方随后逐个 ``finish()``
        提交。深度计数允许停止路径重叠；``end_safety_stop`` 必须成对调用。
        """
        with self._lock:
            self._guard.note_stop()
            self._safety_stop_depth += 1
            gates = list(self._start_gates.values())
            self._start_gates.clear()
        for gate in gates:
            gate.revoke()

    def end_safety_stop(self) -> None:
        """关闭停止作用域；归零后新任务重新可按规则受理（幂等下限为 0）。"""
        with self._lock:
            self._safety_stop_depth = max(0, self._safety_stop_depth - 1)

    def _discard_motion_episode(self, task_id: str) -> None:
        """终态提交后丢弃本地动作回合记录（撤销 gate、停心跳；不是物理停止声明）。"""
        gate = self._start_gates.pop(task_id, None)
        if gate is not None:
            gate.revoke()
        motion = self._motion_port()
        if motion is not None:
            motion.cancel(task_id)

    # ------------------------------------------------------------ 暂停 / 恢复
    def pause(self, task_id: str) -> RobotTask:
        """速度归零、位置保持、任务不终结（GH-48）。

        顺序是刻意的：**先下发板侧停止，成功后才改任务状态**。反过来的话，
        板侧下发失败会留下「daemon 以为暂停了、板子还在跑」的中间态（ADR-0003）。
        """
        with self._lock:
            task = self._pausable(task_id)
            if task.state is TaskState.PAUSED:
                return task  # 幂等：用户可能连说两次「等一下」
            if task.state is not TaskState.RUNNING:
                raise RobotdError(
                    ErrorCode.STATE,
                    f"任务 {task_id} 当前为 {task.state.value}，只有 running 可以暂停",
                    {"task_id": task_id, "state": task.state.value},
                )
            board = self._board()
            if board is None:
                raise RobotdError(
                    ErrorCode.UNAVAILABLE,
                    "无板侧适配，无法确认速度已归零；不进入 paused",
                    {"task_id": task_id},
                )
            if not self._link_ready():
                # 链路不通时不能假装暂停：任务必须提交明确终态，调用方才知道要重新处理。
                self.finish(
                    task_id,
                    TaskState.FAILED,
                    error=TaskError("E_LINK", "板侧链路不可用，无法下发暂停停止"),
                    reason="lost_link",
                )
                raise RobotdError(
                    ErrorCode.LINK,
                    "板侧链路不可用，无法确认速度已归零；任务已按 failed 收尾",
                    {"task_id": task_id},
                )
            try:
                board.notify("stop", {})
            except Exception as exc:  # noqa: BLE001
                self.finish(
                    task_id,
                    TaskState.FAILED,
                    error=TaskError("E_LINK", f"暂停前下发停止失败：{exc}"),
                    reason="lost_link",
                )
                raise RobotdError(
                    ErrorCode.LINK,
                    f"暂停前下发停止失败：{exc}",
                    {"task_id": task_id},
                ) from exc

            expires = self._clock.now_ms() + int(self._pause_max_seconds * 1000)
            paused = self._commit_pause(task_id, expires)
            try:
                self._arm_pause_timer(task_id)
            except Exception as exc:  # noqa: BLE001
                # 不变量：paused 一定有截止时间。定时器都排不上就不能留一个无限期暂停，
                # 按 failed 收尾并如实报内部故障，调用方可以再试。
                log.error("暂停定时器无法建立，任务按内部故障收尾：%s", task_id, exc_info=True)
                self.finish(
                    task_id,
                    TaskState.FAILED,
                    error=TaskError("E_INTERNAL", "无法为暂停建立超时定时器"),
                    reason="internal",
                )
                raise RobotdError(
                    ErrorCode.INTERNAL,
                    "无法为暂停建立超时定时器，任务已按 failed 收尾",
                    {"task_id": task_id},
                ) from exc
            # safety.stopped 只表示停止动作已发生，不是物理静止证明（契约口径）。
            # episode_id 让这次停止能关联回被打断的动作回合（#85 D5.2）。
            self._kernel.emit(
                "safety.stopped",
                reason="task_pause",
                source="host",
                task_id=task_id,
                episode_id=paused.episode_id,
            )
            return paused

    def resume(self, task_id: str) -> RobotTask:
        """从 paused 回到 running；不新建任务、不重发动作能力、不重签审批凭据。"""
        with self._lock:
            task = self.get(task_id)
            if task.state is TaskState.PAUSED and not self._link_ready():
                raise RobotdError(
                    ErrorCode.LINK,
                    "板侧链路不可用，任务保持 paused（到暂停上限会自动取消）",
                    {"task_id": task_id},
                )
            resumed = self._commit_resume(task_id)
            self.clear_pause_timer(task_id)
            return resumed

    def _commit_pause(self, task_id: str, expires: int) -> RobotTask:
        result: list[RobotTask] = []

        def plan(state: RobotStateStore) -> dict[str, Any] | None:
            task = self._require(state, task_id)
            if task.state is TaskState.PAUSED:
                result.append(task)
                return None
            task.state = TaskState.PAUSED
            task.pause_expires_at = int(expires)
            task._paused_at_mono_ns = time.monotonic_ns()
            state.project_tasks()
            result.append(task)
            return {
                "task_id": task.task_id,
                "episode_id": task.episode_id,
                "capability": task.capability,
                "state": task.state.value,
                "progress": round(task.progress, 4),
                "pause_expires_at": task.pause_expires_at,
            }

        self._kernel.commit("task.paused", plan)
        return result[0]

    def _commit_resume(self, task_id: str) -> RobotTask:
        result: list[RobotTask] = []

        def plan(state: RobotStateStore) -> dict[str, Any] | None:
            task = self._require(state, task_id)
            if task.terminal:
                raise RobotdError(
                    ErrorCode.STATE,
                    f"任务 {task_id} 已终结（{task.state.value}），不能恢复",
                    {"task_id": task_id, "state": task.state.value},
                )
            if task.exclusivity is not Exclusivity.MOTION:
                raise RobotdError(
                    ErrorCode.STATE,
                    f"任务 {task_id} 不是运动任务，不能恢复",
                    {"task_id": task_id, "exclusivity": task.exclusivity.value},
                )
            if task.state is TaskState.RUNNING:
                result.append(task)
                return None
            if task.state is not TaskState.PAUSED:
                raise RobotdError(
                    ErrorCode.STATE,
                    f"任务 {task_id} 当前为 {task.state.value}，只有 paused 可以恢复",
                    {"task_id": task_id, "state": task.state.value},
                )
            started = task._paused_at_mono_ns
            paused_ms = 0 if started is None else max(0, (time.monotonic_ns() - started) // 1_000_000)
            task.state = TaskState.RUNNING
            task.pause_expires_at = None
            task._paused_at_mono_ns = None
            state.project_tasks()
            result.append(task)
            return {
                "task_id": task.task_id,
                "episode_id": task.episode_id,
                "capability": task.capability,
                "state": task.state.value,
                "progress": round(task.progress, 4),
                "paused_ms": paused_ms,
            }

        self._kernel.commit("task.resumed", plan)
        return result[0]

    def _pausable(self, task_id: str) -> RobotTask:
        """pause 前的状态校验。抛 ``E_STATE``/``E_NO_TASK``，不碰板侧。"""
        task = self.get(task_id)
        if task.terminal:
            raise RobotdError(
                ErrorCode.STATE,
                f"任务 {task_id} 已终结（{task.state.value}），不能暂停",
                {"task_id": task_id, "state": task.state.value},
            )
        if task.exclusivity is not Exclusivity.MOTION:
            raise RobotdError(
                ErrorCode.STATE,
                f"任务 {task_id} 不是运动任务，不能暂停",
                {"task_id": task_id, "exclusivity": task.exclusivity.value},
            )
        return task

    # ------------------------------------------------------------ 终态
    def interrupt_motion_tasks(self, *, reason: str) -> list[RobotTask]:
        """把未终结（running / paused）的运动任务成批按 ``interrupted`` 收尾。

        用于设备事实让动作失去继续资格的场景（例如板复位：板侧步数已清零，
        旧动作不会再有可信的 ``motion.done``）。每个任务都走 :meth:`finish`
        的同一次提交收尾——终态、``ActionEpisode``、``base_motion`` 释放与心跳
        撤销都是既有语义，这里只决定「哪些任务该收尾」。
        """
        task_ids = self._kernel.read(
            lambda state: [
                task.task_id
                for task in state.tasks.values()
                if task.exclusivity is Exclusivity.MOTION and not task.terminal
            ]
        )
        finished: list[RobotTask] = []
        for task_id in task_ids:
            try:
                # 暂停中的任务也有到期定时器：终结它就不该再等一次 pause_timeout。
                self.clear_pause_timer(task_id)
                finished.append(self.finish(task_id, TaskState.CANCELLED, reason=reason))
            except RobotdError as exc:
                # 并发终态（同一时刻的 stop/取消）已经收尾过：不再动，但留痕。
                log.warning("按 %s 收尾任务 %s 失败：%s", reason, task_id, exc)
        return finished

    def finish(
        self,
        task_id: str,
        state: TaskState,
        *,
        error: TaskError | None = None,
        reason: str | None = None,
        task_result: TaskResult | None = None,
    ) -> RobotTask:
        """提交终态。**只提交一次**：已终结的任务重复调用直接返回原记录。

        ``task_result`` 用于动作事实给出的精确结论（例如 ``motion.done`` 的
        ``board_reported``）；省略时按终态与原始原因生成保守结果（goal 未知、
        证据 unknown）。``ActionEpisode.outcome`` 与 ``TaskResult.lifecycle`` 同源
        （安全停止是 interrupted），不再接受单独 outcome 参数，避免两个写入点。
        """
        if not state.terminal:
            raise ValueError("finish() 只接受终态")
        # 终态事件名在函数内用字面量表：契约门禁按源码枚举，模块级常量会让它看不见。
        event_map = {
            TaskState.COMPLETED: "task.completed",
            TaskState.FAILED: "task.failed",
            TaskState.CANCELLED: "task.cancelled",
        }
        with self._lock:
            result: list[RobotTask] = []

            def plan(staged: RobotStateStore) -> dict[str, Any] | None:
                task = self._require(staged, task_id)
                if task.terminal:
                    result.append(task)
                    return None
                task.state = state
                task.finished_at = self._clock.now_ms()
                task.error = error
                task.reason = reason
                task.result = (
                    task_result
                    if task_result is not None
                    else self._default_result(state, error=error, reason=reason)
                )
                # paused 的截止时间属于「这次暂停」，任务终结后必须清掉。
                task.pause_expires_at = None
                task._paused_at_mono_ns = None
                if state is TaskState.COMPLETED:
                    task.progress = 1.0
                self._arbiter.release(staged, task)
                episode = staged.episodes.get(task.episode_id)
                if episode is not None and episode.open:
                    # ActionEpisode 的 outcome 与 TaskResult.lifecycle 同源：动作
                    # 「为什么结束」。安全停止时它是 interrupted，不是 cancelled。
                    episode.close(task.result.lifecycle, reason)
                staged.project_tasks()
                result.append(task)
                return self._finish_payload(task, state, error=error, reason=reason)

            self._kernel.commit(event_map[state], plan)
            self._discard_motion_episode(task_id)
            return result[0]

    @staticmethod
    def _default_result(
        state: TaskState,
        *,
        error: TaskError | None,
        reason: str | None,
        evidence: str = "unknown",
    ) -> TaskResult:
        """按终态与原始原因生成保守结果；cancelled 的 interrupted 例外查同一张表。"""
        if state is TaskState.COMPLETED:
            return TaskResult(lifecycle="completed", goal_achieved=None, evidence=evidence, reason=reason)
        return TaskResult(
            lifecycle=_lifecycle_for(state, reason),
            goal_achieved=None,
            evidence=evidence,
            reason=reason,
            error=error if state is TaskState.FAILED else None,
        )

    @staticmethod
    def _finish_payload(
        task: RobotTask,
        state: TaskState,
        *,
        error: TaskError | None,
        reason: str | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "task_id": task.task_id,
            "episode_id": task.episode_id,
            "capability": task.capability,
            "state": state.value,
            "progress": round(task.progress, 4),
        }
        if state is TaskState.FAILED:
            payload["error"] = (error or TaskError("E_INTERNAL", "未提供错误")).to_public()
            payload["reason"] = _event_reason(state, reason)
        elif state is TaskState.CANCELLED:
            payload["reason"] = _event_reason(state, reason)
        return payload

    def expire_paused_task(self, task_id: str, *, announced: bool) -> bool:
        """``paused → cancelled(reason=pause_timeout)`` 的原子收尾（GH-48）。

        整段到期收尾在 Task Executive 的锁内完成，所以 ``resume`` 与暂停到期不会
        交错：恢复先到 → 返回 ``False``；到期先到 → 任务先变 ``cancelled``，
        后续恢复只能拿到 ``409/E_STATE``。时间线事件发不出去也不能把任务留在
        没有定时器的 ``paused``，所以这里吞掉发射异常、照常收尾。
        """
        with self._lock:
            task = self.get(task_id)
            if task.state is not TaskState.PAUSED:
                return False
            try:

                def expired_plan(staged: RobotStateStore) -> dict[str, Any]:
                    current = staged.tasks.get(task_id)
                    return {
                        "task_id": task_id,
                        "episode_id": current.episode_id if current is not None else task.episode_id,
                        "state": current.state.value if current is not None else task.state.value,
                        "progress": round(current.progress if current is not None else task.progress, 4),
                        "announced": announced,
                    }

                self._kernel.commit("task.pause_expired", expired_plan)
            except Exception:  # noqa: BLE001 - 时间线缺一条也不许留下无上限的 paused
                log.warning("暂停超时事件未能发出 %s（仍按 cancelled 收尾）", task_id, exc_info=True)
            self.finish(task_id, TaskState.CANCELLED, reason="pause_timeout")
            return True

    # ------------------------------------------------------------ 暂停定时器
    def _arm_pause_timer(self, task_id: str) -> None:
        with self._pause_lock:
            self._pause_token_seq += 1
            token = self._pause_token_seq
            timer = self._schedule(
                int(self._pause_max_seconds * 1000),
                lambda: self._on_pause_expired(task_id, token),
            )
            self._pause_timers[task_id] = (token, timer)

    def clear_pause_timer(self, task_id: str) -> None:
        """撤销某任务的暂停到期定时（resume / stop / cancel / 终结时调用）。幂等。"""
        with self._pause_lock:
            entry = self._pause_timers.pop(task_id, None)
        if entry is None:
            return
        cancel = getattr(entry[1], "cancel", None)
        if cancel is not None:
            try:
                cancel()
            except Exception:  # noqa: BLE001 - 取消失败不影响状态；到期回调会自查状态
                log.debug("撤销暂停定时失败 %s", task_id, exc_info=True)

    def _on_pause_expired(self, task_id: str, token: int) -> None:
        """暂停超过上限：转 cancelled 并尽力播报固定提示。

        自查两个条件再动手：定时器仍是这一代（token 相同），且任务确实还在 paused。
        终态转移由 :meth:`expire_paused_task` 在同一把锁里重新确认。
        """
        with self._pause_lock:
            entry = self._pause_timers.get(task_id)
            if entry is None or entry[0] != token:
                return
            self._pause_timers.pop(task_id, None)
        try:
            task = self.get(task_id)
        except RobotdError:
            return
        if task.state is not TaskState.PAUSED:
            return
        # 到期收尾前再下发一次停止：任务要转终态了，不能只改任务表。
        board = self._board()
        if board is not None and self._link_ready():
            try:
                board.notify("stop", {})
            except Exception:  # noqa: BLE001
                log.warning("暂停超时前下发停止失败 %s", task_id, exc_info=True)
        announced = self._announce_pause_expired()
        try:
            expired = self.expire_paused_task(task_id, announced=announced)
        except RobotdError:
            return
        if not expired:
            log.debug("暂停到期时任务已不在 paused，跳过收尾：%s", task_id)

    def _announce_pause_expired(self) -> bool:
        """尽力播报「等太久了，我先停下了」；不伪造已播报。"""
        if self._announcer is None:
            return False
        try:
            return bool(self._announcer.announce_pause_expired())
        except Exception:  # noqa: BLE001
            log.warning("暂停超时提示未能播报（音频桥不可用）", exc_info=True)
            return False

    # ------------------------------------------------------------ 音频完成端口
    def audio_unavailable(self, task_id: str, exc: BaseException) -> RobotTask:
        """受理后音频动作没能开始：按 ``E_UNAVAILABLE`` 失败收尾（策略不在 handler 里）。"""
        return self.finish(
            task_id,
            TaskState.FAILED,
            error=TaskError("E_UNAVAILABLE", str(exc)),
            reason="audio_unavailable",
        )

    def abort_finished(self, task_id: str, *, played: bool) -> RobotTask:
        """``speech.abort`` 正常结束：播报被中止或本来没有播报，都算 completed。"""
        return self.finish(
            task_id,
            TaskState.COMPLETED,
            reason="aborted" if played else "no_active_playback",
        )

    def utterance_finished(self, task_id: str | None, outcome: str, reason: str | None) -> None:
        """一轮「听」结束 → 收尾任务。**失败与取消要分清**（R14）。"""
        if not task_id:
            return
        try:
            if outcome == "failed":
                self.finish(
                    task_id,
                    TaskState.FAILED,
                    error=TaskError("E_UNAVAILABLE", f"语音桥故障：{reason or '未知'}"),
                    reason=reason or "bridge_exit",
                )
            elif outcome == "cancelled":
                self.finish(task_id, TaskState.CANCELLED, reason=reason or "cancelled")
            else:
                self.finish(task_id, TaskState.COMPLETED)
        except Exception:  # noqa: BLE001
            log.debug("收尾听任务 %s 失败（可能已被取消）", task_id, exc_info=True)

    def response_finished(self, task_id: str | None, outcome: str) -> None:
        if not task_id:
            return
        try:
            if outcome == "failed":
                self.finish(
                    task_id,
                    TaskState.FAILED,
                    error=TaskError("E_UNAVAILABLE", "播报期间语音桥退出"),
                    reason="bridge_exit",
                )
            elif outcome == "cancelled":
                self.finish(task_id, TaskState.CANCELLED, reason="interrupted")
            else:
                self.finish(task_id, TaskState.COMPLETED)
        except Exception:  # noqa: BLE001
            log.debug("收尾播报任务 %s 失败（可能已被取消）", task_id, exc_info=True)
