"""串口 Motion Adapter（GH-89）。

职责边界：

- 用户意图 ``distance_m`` / ``speed_mps`` → 板侧步数/现有 v2 move 参数；
- 运动期间按 ``heartbeat_hz`` 发 ``velocity`` 续板侧看门狗；
- 把板侧 ``motion.done`` / ``motion.aborted`` 补成契约事实，交给 Task Executive。

它**不**创建/终结 RobotTask，也不把串口写成功或 ``motion.done`` 当成物理达成。
所有写帧都经过 ``MotionStartGate.emit_frame()``；停止撤销 gate 后不会再出现
``move``/``velocity`` 帧。

板侧事实的归属（GH-98）
-----------------------

线协议 v3 起，动作事实**必须**回带发起它的那条命令的 ``id``。归属只按这个 id：

- ``exact``：id 匹配到一个**进行中**的动作回合；
- ``late``：id 匹配到一个**已终结**的回合——事实照原样交给 Task Executive，由
  ``first_terminal_wins`` 决定是否忽略。**它不会被记到当前在跑的动作上**，这正是
  GH-98 的缺陷点。

其余情况一律**丢弃并记入** ``SerialMotion.attribution``（带 ``consumed=False``）：
没有 id（``unlabelled``，v3 起即违约）、id 对不上任何已知回合（``unknown_id``）。
**没有「按最近一次动作推断」这条退路**：板子、固件、robotd 同仓、人工刷写，不存在
新旧混跑，所以一条没有 id 的事实只可能来自人为在串口终端敲的命令，或来自刷漏的固件。
宁可少报一条事实，也不产生一条归属错误的事实——后者会让任务以 ``completed`` 收尾
（假成功）。
"""

from __future__ import annotations

import logging
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from ..core.errors import ErrorCode, RobotdError
from ..interfaces.ports import BoardPort, MotionStartGatePort

log = logging.getLogger("robotd.device.motion")

#: 保留多少个已终结动作回合的 id，用于把「晚到事实」认回来（不是用于猜测归属）。
_CLOSED_MOVES_KEPT = 32

#: ``SerialMotion.attribution`` 保留多少条归属结论。
_ATTRIBUTION_KEPT = 64


@dataclass(frozen=True)
class _ActiveMove:
    task_id: str
    episode_id: str
    action: str
    distance_m: float | None
    speed_mps: float | None
    steps: int
    left_steps: int
    right_steps: int
    gate: MotionStartGatePort | None
    angle_rad: float | None = None
    direction: str | None = None
    #: 发起 ``move`` 帧的串口请求 id；板侧在动作事实里回填它。老固件为 None。
    request_id: int | None = None


class _ImmediateReply:
    """给没有 ``begin_request`` 的窄 BoardPort 用的同步应答包装。"""

    def __init__(self, data: Any) -> None:
        self._data = data

    def wait(self, timeout_ms: int | None = None) -> Any:
        return self._data


class SerialMotion:
    """``MotionEpisodePort`` 的串口实现。"""

    kind = "serial"

    def __init__(
        self,
        board: BoardPort,
        *,
        steps_per_m: Callable[[], float | None],
        wheelbase_mm: Callable[[], float | None] | None = None,
        heartbeat_hz: float,
        board_reply_timeout_ms: int,
        emit: Callable[[str, Mapping[str, Any]], Any] | None = None,
        on_motion_event: Callable[[str, Mapping[str, Any]], Any] | None = None,
    ) -> None:
        self._board = board
        self._steps_per_m = steps_per_m
        self._wheelbase_mm = wheelbase_mm or (lambda: None)
        self._heartbeat_hz = float(heartbeat_hz)
        self._board_reply_timeout_ms = int(board_reply_timeout_ms)
        self._emit = emit or (lambda _event, _payload: None)
        self._on_motion_event = on_motion_event or (lambda _event, _payload: None)
        self._lock = threading.Lock()
        #: task_id → **仍在进行**的动作回合。终态后从这移出（见 ``_closed``），
        #: 否则「最近一次动作」会被晚到事实当成归属依据（GH-98）。
        self._moves: dict[str, _ActiveMove] = {}
        #: 仍在进行的动作回合。
        self._active: set[str] = set()
        #: request_id → 已终结的动作回合（有界 FIFO）。**只用于把晚到事实认回它
        #: 自己的回合**，绝不作为「不知道归属时」的候选集合。
        self._closed: OrderedDict[int, _ActiveMove] = OrderedDict()
        self._heartbeats: dict[str, tuple[threading.Event, threading.Thread]] = {}
        #: 测试/诊断：每条板侧动作事实的归属结论（``consumed`` 为 False 即被丢弃）。
        self.attribution: list[dict[str, Any]] = []
        #: 测试/诊断：start 调用历史（不代表物理动作）。
        self.started: list[dict[str, Any]] = []

    # ------------------------------------------------------------ MotionEpisodePort
    def validate_move(self, *, distance_m: float, speed_mps: float | None = None) -> None:
        self._steps_for(distance_m)
        if speed_mps is not None and (not math.isfinite(float(speed_mps)) or float(speed_mps) <= 0):
            raise RobotdError(
                ErrorCode.VALIDATION,
                "speed_mps 必须是大于 0 的速度大小",
                {"field": "speed_mps"},
            )

    def validate_rotate(self, *, angle_rad: float) -> None:
        self._rotate_steps_for(angle_rad)

    def start(
        self,
        *,
        task_id: str,
        episode_id: str,
        action: str = "move_distance",
        distance_m: float,
        speed_mps: float | None = None,
        start_gate: MotionStartGatePort | None = None,
    ) -> None:
        steps, steps_per_m = self._steps_for(distance_m)
        move = _ActiveMove(
            task_id=task_id,
            episode_id=episode_id,
            action=action,
            distance_m=float(distance_m),
            speed_mps=None if speed_mps is None else float(speed_mps),
            steps=steps,
            left_steps=steps,
            right_steps=steps,
            gate=start_gate,
        )
        args: dict[str, Any] = {"left": steps, "right": steps}
        if speed_mps is not None:
            args["speed"] = float(speed_mps)
        self._dispatch(move, "move", args, steps_per_m)

    def start_rotate(
        self,
        *,
        task_id: str,
        episode_id: str,
        angle_rad: float,
        start_gate: MotionStartGatePort | None = None,
    ) -> None:
        """把 typed rotate 映射为板侧 ``rotate`` op（带符号步数）。"""
        steps, steps_per_m = self._rotate_steps_for(angle_rad)
        angle = float(angle_rad)
        move = _ActiveMove(
            task_id=task_id,
            episode_id=episode_id,
            action="rotate",
            distance_m=None,
            speed_mps=None,
            steps=steps,
            left_steps=steps,
            right_steps=-steps,
            gate=start_gate,
            angle_rad=angle,
            direction="left" if angle > 0 else "right",
        )
        self._dispatch(move, "rotate", {"steps": steps}, steps_per_m)

    def _dispatch(
        self,
        move: _ActiveMove,
        op: str,
        args: dict[str, Any],
        steps_per_m: float,
    ) -> None:
        """登记动作回合，经 gate 写首帧，等待应答并启动心跳。"""
        task_id = move.task_id
        with self._lock:
            self._moves[task_id] = move
            self._active.add(task_id)
            self.started.append(self._started_record(move, steps_per_m))

        pending_box: dict[str, Any] = {}

        def write() -> None:
            begin = getattr(self._board, "begin_request", None)
            if callable(begin):
                pending_box["pending"] = begin(
                    op,
                    args,
                    timeout_ms=self._board_reply_timeout_ms,
                )
            else:
                # 老/窄 BoardPort 只有同步 request：这是测试替身路径；生产 SerialBoard
                # 走 begin_request，把慢应答留在 gate 外。
                pending_box["pending"] = _ImmediateReply(
                    self._board.request(op, args, timeout_ms=self._board_reply_timeout_ms)
                )

        start_gate = move.gate
        if start_gate is not None:
            try:
                wrote = start_gate.emit_frame(write)
            except Exception:
                self._cleanup(task_id)
                raise
            if not wrote:
                self._cleanup(task_id)
                return
        else:
            try:
                write()
            except Exception:
                self._cleanup(task_id)
                raise

        pending = pending_box.get("pending")
        if pending is None:
            self._cleanup(task_id)
            return
        # 请求 id 只有写完帧之后才拿得到：回填而不是构造参数。
        request_id = getattr(pending, "request_id", None)
        if request_id is not None:
            move = self._bind_request_id(move, int(request_id))
        try:
            data = pending.wait(self._board_reply_timeout_ms)
        except RobotdError:
            self._cleanup(task_id)
            if start_gate is not None and start_gate.revoked:
                return
            raise
        if start_gate is not None and start_gate.revoked:
            self._cleanup(task_id)
            return

        self._emit_plan(move, data, steps_per_m)
        if start_gate is not None and start_gate.revoked:
            self._cleanup(task_id)
            return
        self._start_heartbeat(move)

    @staticmethod
    def _started_record(move: _ActiveMove, steps_per_m: float) -> dict[str, Any]:
        return {
            "task_id": move.task_id,
            "episode_id": move.episode_id,
            "action": move.action,
            "distance_m": move.distance_m,
            "angle_rad": move.angle_rad,
            "direction": move.direction,
            "speed_mps": move.speed_mps,
            "steps": move.steps,
            "steps_per_m": steps_per_m,
            "request_id": None,
        }

    def cancel(self, task_id: str) -> None:
        """停止心跳并丢弃动作回合；幂等，不是物理停止。"""
        self._cleanup(task_id)

    def close(self) -> None:
        with self._lock:
            task_ids = list(self._active)
        for task_id in task_ids:
            self._cleanup(task_id)

    # ------------------------------------------------------------ 板侧事实
    def handle_board_event(self, event_type: str, payload: Mapping[str, Any] | None) -> bool:
        """把板侧推送转成契约事实；返回是否消费。

        归属规则见模块 docstring：**只按板侧回填的请求 id 归属，绝不猜**。无法
        归属时返回 False 并记入 ``self.attribution``，绝不落到「最近一次动作」上。
        """
        if event_type not in {"motion.done", "motion.aborted"}:
            # 不是动作终态事实（如 motion.progress）：不归属、不留痕，交给调用方。
            return False
        payload = dict(payload or {})
        move, attribution = self._attribute(event_type, payload)
        if move is None:
            return False

        if event_type == "motion.done":
            self._stop_heartbeat(move.task_id)
            fact: dict[str, Any] = {
                "task_id": move.task_id,
                "episode_id": move.episode_id,
                "action": move.action,
                "attribution": attribution,
                "evidence": "board_reported",
            }
            reported = _reported_steps(payload.get("steps"))
            if reported is not None:
                fact["reported_steps"] = reported
            self._emit("motion.done", fact)
            self._on_motion_event("motion.done", fact)
            return True

        if event_type == "motion.aborted":
            self._stop_heartbeat(move.task_id)
            reason = _abort_reason(payload.get("reason"))
            # 板侧 ``hb_age_ms`` 是看门狗诊断值，不是动作契约字段：这里不把它复制进
            # ``motion.aborted`` payload（枚举与形状都不扩）。同一次自主停机补发的
            # ``safety.stopped`` 会带同一个诊断值，由 StopCoordinator 放进 safety
            # detail（GH-108）；动作事实本身只表达「这一回合被板侧中止」。
            fact = {
                "task_id": move.task_id,
                "episode_id": move.episode_id,
                "action": move.action,
                "reason": reason,
                "attribution": attribution,
                "evidence": "unknown" if reason == "link_lost" else "board_reported",
            }
            self._emit("motion.aborted", fact)
            self._on_motion_event("motion.aborted", fact)
            return True
        return False

    def _attribute(self, event_type: str, payload: Mapping[str, Any]) -> tuple[_ActiveMove | None, str]:
        """决定这条板侧事实属于哪个动作回合；无法决定时返回 ``(None, 原因)``。"""
        claimed = _claimed_request_id(payload)
        if claimed is None:
            # v3 起动作事实必须带 id。没有 id 只可能来自串口终端手工敲的命令，
            # 或来自刷漏的固件——两种都不属于本进程发出的任何回合。
            self._note(event_type, None, "unlabelled")
            log.warning("板侧 %s 没有请求 id（线协议 v3 起必须带），已丢弃", event_type)
            return None, "unlabelled"

        with self._lock:
            active = [self._moves[task_id] for task_id in self._active if task_id in self._moves]
            closed = self._closed.get(claimed)

        matched = [move for move in active if move.request_id == claimed]
        if matched:
            if len(matched) > 1:  # 请求 id 单调不重用；出现即内部错误，取最后一个并留痕
                log.error("多个进行中动作声称同一个请求 id=%s：%s", claimed, event_type)
            return matched[-1], "exact"
        if closed is not None:
            # 晚到事实：认回**它自己的**回合（已终结）。是否改写终态由 Task
            # Executive 的 ``first_terminal_wins`` 决定，适配层不替它判。
            log.warning(
                "板侧 %s 晚到（id=%s，任务 %s 已终结）；按它自己的回合记账，不改写当前动作",
                event_type,
                claimed,
                closed.task_id,
            )
            self._note(event_type, claimed, "late", task_id=closed.task_id)
            return closed, "late"
        self._note(event_type, claimed, "unknown_id")
        log.warning("板侧 %s 的 id=%s 对不上任何动作回合，已丢弃", event_type, claimed)
        return None, "unknown_id"

    def _note(
        self,
        event_type: str,
        request_id: int | None,
        reason: str,
        *,
        task_id: str | None = None,
    ) -> None:
        """记录一次归属结论。``consumed`` 为 False 表示事实被丢弃（不是被忽略）。"""
        with self._lock:
            self.attribution.append(
                {
                    "event": event_type,
                    "id": request_id,
                    "attribution": reason,
                    "task_id": task_id,
                    "consumed": task_id is not None,
                }
            )
            del self.attribution[:-_ATTRIBUTION_KEPT]

    def _bind_request_id(self, move: _ActiveMove, request_id: int) -> _ActiveMove:
        """把串口请求 id 绑到动作回合上；回合已被终结/替换时不复活记录。"""
        bound = replace(move, request_id=request_id)
        with self._lock:
            if self._moves.get(move.task_id) is not move:
                return move
            self._moves[move.task_id] = bound
            for item in reversed(self.started):
                if item["task_id"] == move.task_id and item["episode_id"] == move.episode_id:
                    item["request_id"] = request_id
                    break
        return bound

    # ------------------------------------------------------------ 心跳
    def _start_heartbeat(self, move: _ActiveMove) -> None:
        stop = threading.Event()
        interval = 1.0 / max(4.0, self._heartbeat_hz)
        v = float(move.speed_mps) if move.speed_mps is not None else 0.0

        def loop() -> None:
            while not stop.is_set():
                gate = move.gate
                try:
                    if gate is not None:
                        ok = gate.emit_frame(lambda: self._board.notify("velocity", {"v": v, "w": 0.0}))
                        if not ok:
                            return
                    else:
                        self._board.notify("velocity", {"v": v, "w": 0.0})
                except Exception:  # noqa: BLE001 - 链路问题由 device.lost 路径兜底
                    log.warning("板侧心跳停止 %s", move.task_id, exc_info=True)
                    return
                if stop.wait(interval):
                    return

        thread = threading.Thread(
            target=loop,
            name=f"robotd-heartbeat-{move.task_id}",
            daemon=True,
        )
        with self._lock:
            previous = self._heartbeats.pop(move.task_id, None)
            self._heartbeats[move.task_id] = (stop, thread)
        if previous is not None:
            previous[0].set()
        thread.start()

    def _stop_heartbeat(self, task_id: str) -> None:
        with self._lock:
            entry = self._heartbeats.pop(task_id, None)
        if entry is not None:
            entry[0].set()

    def _cleanup(self, task_id: str) -> None:
        with self._lock:
            self._active.discard(task_id)
            entry = self._heartbeats.pop(task_id, None)
            move = self._moves.pop(task_id, None)
            if move is not None and move.request_id is not None:
                # 只在**有 id** 时才留档：没有 id 的回合无法被晚到事实认回来，
                # 留一条无键记录只会变成另一个「按最近动作猜」的入口。
                self._closed[move.request_id] = move
                self._closed.move_to_end(move.request_id)
                while len(self._closed) > _CLOSED_MOVES_KEPT:
                    self._closed.popitem(last=False)
        if entry is not None:
            entry[0].set()

    # ------------------------------------------------------------ 换算
    def _steps_for(self, distance_m: float) -> tuple[int, float]:
        steps_per_m = self._require_steps_per_m("米")
        distance = float(distance_m)
        if not math.isfinite(distance):
            raise RobotdError(ErrorCode.VALIDATION, "distance_m 必须是有限数值", {"field": "distance_m"})
        steps = int(round(distance * steps_per_m))
        if steps == 0:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "distance_m 小于一步，板侧无法执行一个非零位移",
                {"field": "distance_m", "steps_per_m": steps_per_m},
            )
        return steps, steps_per_m

    def _rotate_steps_for(self, angle_rad: float) -> tuple[int, float]:
        """角度 → 板侧 ``rotate`` 的带符号步数（每轮弧长 steps）。

        ``Pose`` 约定 theta 逆时针为正（左转）；板侧 ``rotate`` 的 steps > 0 让左轮
        前进、右轮后退，即顺时针（右转）。因此对外角度取反后再下发。真实转动方向
        与到位归真机验收（#113），这里只冻结 host→board 的换算与符号。
        """
        steps_per_m = self._require_steps_per_m("角度")
        raw_wheelbase = self._wheelbase_mm()
        try:
            wheelbase_mm = float(raw_wheelbase)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                "串口 hello 未提供有效的 wheelbase_mm，无法把角度换算成板侧步数",
                {"field": "wheelbase_mm"},
            ) from None
        if not math.isfinite(wheelbase_mm) or wheelbase_mm <= 0:
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                "串口 hello 的 wheelbase_mm 必须是有限正数",
                {"field": "wheelbase_mm", "value": raw_wheelbase},
            )
        angle = float(angle_rad)
        if not math.isfinite(angle):
            raise RobotdError(ErrorCode.VALIDATION, "angle_rad 必须是有限数值", {"field": "angle_rad"})
        if angle == 0.0:
            raise RobotdError(ErrorCode.VALIDATION, "angle_rad 必须不为 0", {"field": "angle_rad"})
        arc_m = abs(angle) * (wheelbase_mm / 1000.0) / 2.0
        steps = int(round(arc_m * steps_per_m))
        if steps == 0:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "angle_rad 小于一步，板侧无法执行一个非零旋转",
                {"field": "angle_rad", "steps_per_m": steps_per_m, "wheelbase_mm": wheelbase_mm},
            )
        return (-steps if angle > 0 else steps), steps_per_m

    def _require_steps_per_m(self, unit_label: str) -> float:
        raw = self._steps_per_m()
        try:
            steps_per_m = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                f"串口 hello 未提供有效的 steps_per_m，无法把{unit_label}换算成板侧步数",
                {"field": "steps_per_m"},
            ) from None
        if not math.isfinite(steps_per_m) or steps_per_m <= 0:
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                f"串口 hello 未提供有效的 steps_per_m，无法把{unit_label}换算成板侧步数",
                {"field": "steps_per_m", "value": raw},
            )
        return steps_per_m

    def _emit_plan(self, move: _ActiveMove, data: Any, steps_per_m: float) -> None:
        eta_ms = data.get("eta_ms") if isinstance(data, Mapping) else None
        if not isinstance(eta_ms, (int, float)) or eta_ms <= 0:
            eta_ms = None
            if move.speed_mps is not None:
                step_rate = abs(move.speed_mps) * steps_per_m
                if step_rate > 0:
                    eta_ms = int(abs(move.steps) / step_rate * 1000)
        payload: dict[str, Any] = {
            "task_id": move.task_id,
            "episode_id": move.episode_id,
            "left_steps": move.left_steps,
            "right_steps": move.right_steps,
        }
        if eta_ms is not None:
            payload["eta_ms"] = int(eta_ms)
        try:
            self._emit("motion.plan", payload)
        except Exception:  # noqa: BLE001 - 计划摘要失败不应让已写出的动作变成假成功
            log.warning("发送 motion.plan 失败 %s", move.task_id, exc_info=True)


def _claimed_request_id(payload: Mapping[str, Any]) -> int | None:
    """板侧回填的请求 id。

    ``bool`` 必须排除（``True == 1`` 会匹配到 id=1 的动作）；非整数（如 ``2.0``）
    一律当作「没有 id」，因为它的来源不可信。
    """
    raw = payload.get("id")
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw


def _reported_steps(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    if isinstance(raw, (list, tuple)):
        values = [abs(int(v)) for v in raw if isinstance(v, (int, float)) and not isinstance(v, bool)]
        return max(values) if values else None
    return None


def _abort_reason(raw: Any) -> str:
    value = str(raw or "internal")
    if value == "watchdog":
        # 看门狗是**安全**事件（``safety.stopped{reason:"watchdog"}``）；动作事实只记
        # 「被板侧中止」。用已登记的 board_abort，不扩 motion.aborted 枚举（GH-108）。
        return "board_abort"
    if value in {"stop", "board_abort", "link_lost", "timeout", "fault", "internal"}:
        return value
    return "internal"
