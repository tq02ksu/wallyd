"""串口 Motion Adapter（GH-89）。

职责边界：

- 用户意图 ``distance_m`` / ``speed_mps`` → 板侧步数/现有 v2 move 参数；
- 运动期间按 ``heartbeat_hz`` 发 ``velocity`` 续板侧看门狗；
- 把板侧 ``motion.done`` / ``motion.aborted`` 补成契约事实，交给 Task Executive。

它**不**创建/终结 RobotTask，也不把串口写成功或 ``motion.done`` 当成物理达成。
所有写帧都经过 ``MotionStartGate.emit_frame()``；停止撤销 gate 后不会再出现
``move``/``velocity`` 帧。
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..core.errors import ErrorCode, RobotdError
from ..interfaces.ports import BoardPort, MotionStartGatePort

log = logging.getLogger("robotd.device.motion")


@dataclass(frozen=True)
class _ActiveMove:
    task_id: str
    episode_id: str
    action: str
    distance_m: float
    speed_mps: float | None
    steps: int
    gate: MotionStartGatePort | None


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
        heartbeat_hz: float,
        board_reply_timeout_ms: int,
        emit: Callable[[str, Mapping[str, Any]], Any] | None = None,
        on_motion_event: Callable[[str, Mapping[str, Any]], Any] | None = None,
    ) -> None:
        self._board = board
        self._steps_per_m = steps_per_m
        self._heartbeat_hz = float(heartbeat_hz)
        self._board_reply_timeout_ms = int(board_reply_timeout_ms)
        self._emit = emit or (lambda _event, _payload: None)
        self._on_motion_event = on_motion_event or (lambda _event, _payload: None)
        self._lock = threading.Lock()
        #: task_id → 最近一次 start 的动作回合；终态后保留供晚到板侧事实重放。
        self._moves: dict[str, _ActiveMove] = {}
        #: 仍在进行的动作回合。
        self._active: set[str] = set()
        self._heartbeats: dict[str, tuple[threading.Event, threading.Thread]] = {}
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
            gate=start_gate,
        )
        with self._lock:
            self._moves[task_id] = move
            self._active.add(task_id)
            self.started.append(
                {
                    "task_id": task_id,
                    "episode_id": episode_id,
                    "action": action,
                    "distance_m": move.distance_m,
                    "speed_mps": move.speed_mps,
                    "steps": steps,
                    "steps_per_m": steps_per_m,
                }
            )

        args: dict[str, Any] = {"left": steps, "right": steps}
        if speed_mps is not None:
            args["speed"] = float(speed_mps)
        pending_box: dict[str, Any] = {}

        def write() -> None:
            begin = getattr(self._board, "begin_request", None)
            if callable(begin):
                pending_box["pending"] = begin(
                    "move",
                    args,
                    timeout_ms=self._board_reply_timeout_ms,
                )
            else:
                # 老/窄 BoardPort 只有同步 request：这是测试替身路径；生产 SerialBoard
                # 走 begin_request，把慢应答留在 gate 外。
                pending_box["pending"] = _ImmediateReply(
                    self._board.request("move", args, timeout_ms=self._board_reply_timeout_ms)
                )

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
        """把板侧推送转成契约事实；返回是否消费。"""
        payload = dict(payload or {})
        with self._lock:
            active = [self._moves[task_id] for task_id in self._active]
            moves = active or list(self._moves.values())
        if not moves:
            log.debug("板侧 %s 没有进行中的动作，忽略", event_type)
            return False
        move = moves[-1]

        if event_type == "motion.done":
            self._stop_heartbeat(move.task_id)
            fact: dict[str, Any] = {
                "task_id": move.task_id,
                "episode_id": move.episode_id,
                "action": move.action,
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
            fact = {
                "task_id": move.task_id,
                "episode_id": move.episode_id,
                "action": move.action,
                "reason": reason,
                "evidence": "unknown" if reason == "link_lost" else "board_reported",
            }
            self._emit("motion.aborted", fact)
            self._on_motion_event("motion.aborted", fact)
            return True
        return False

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
        if entry is not None:
            entry[0].set()

    # ------------------------------------------------------------ 换算
    def _steps_for(self, distance_m: float) -> tuple[int, float]:
        raw = self._steps_per_m()
        try:
            steps_per_m = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                "串口 hello 未提供有效的 steps_per_m，无法把米换算成板侧步数",
                {"field": "steps_per_m"},
            ) from None
        if not math.isfinite(steps_per_m) or steps_per_m <= 0:
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                "串口 hello 未提供有效的 steps_per_m，无法把米换算成板侧步数",
                {"field": "steps_per_m", "value": raw},
            )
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
            "left_steps": move.steps,
            "right_steps": move.steps,
        }
        if eta_ms is not None:
            payload["eta_ms"] = int(eta_ms)
        try:
            self._emit("motion.plan", payload)
        except Exception:  # noqa: BLE001 - 计划摘要失败不应让已写出的动作变成假成功
            log.warning("发送 motion.plan 失败 %s", move.task_id, exc_info=True)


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
        return "board_abort"
    if value in {"stop", "board_abort", "link_lost", "timeout", "fault", "internal"}:
        return value
    return "internal"
