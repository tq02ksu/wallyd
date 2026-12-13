"""Fake Motion：离线纵向链的动作事实来源（GH-86）。

它不是运动控制实现，也不碰真实串口/板卡。只在 ``--sim`` 装配，由测试或
仿真入口显式驱动：

- ``start(...)`` 记住当前动作回合；有 ``start_gate`` 时只在其允许时写出首帧，
  撤销/终态之后不再增长 ``frames``；
- ``complete()`` 先发出 ``motion.done`` 事实，再交给 Task Executive 收尾；
- ``abort(reason, evidence)`` 发出 ``motion.aborted`` 事实；
- ``cancel(task_id)`` 只丢弃「进行中」标记（终态清理），不产生事实、不是物理停止。

事实事件本身不修改任务状态（``no_state``）；终态由 Task Executive 在消费事实
后的单次提交里落账。这样「动作结束」和「任务终态」不会混在一个状态层。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..interfaces.ports import MotionStartGatePort

log = logging.getLogger("robotd.motion.fake")


@dataclass(frozen=True)
class _ActiveMove:
    task_id: str
    episode_id: str
    action: str
    distance_m: float | None = None
    angle_rad: float | None = None
    direction: str | None = None
    speed_mps: float | None = None


class FakeMotion:
    """测试驱动的 fake Motion。无内部运动学，只产生动作回合事实。"""

    kind = "fake"

    def __init__(
        self,
        *,
        emit: Callable[[str, Mapping[str, Any]], Any],
        on_motion_event: Callable[[str, Mapping[str, Any]], Any],
    ) -> None:
        self._emit = emit
        self._on_motion_event = on_motion_event
        self._lock = threading.Lock()
        #: task_id → 最近一次 start 的动作回合；终态后仍保留一份，供「晚到事实」
        #: 重放（Task Executive 会忽略已终态任务的事实）。它不代表动作还在进行。
        self._moves: dict[str, _ActiveMove] = {}
        #: 仍在进行的动作回合；``active()`` 与无 task_id 的 complete/abort 只看它。
        self._active: set[str] = set()
        #: ``start`` 调用历史：测试用它证明受理/幂等重放只启动一次动作。
        self.started: list[dict[str, Any]] = []
        #: 真正下发的运动帧（每帧一行）。``start_gate`` 撤销时这里不会增长，
        #: 是「停止后零运动帧」的直接证据。
        self.frames: list[dict[str, Any]] = []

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
        move = _ActiveMove(
            task_id=task_id,
            episode_id=episode_id,
            action=action,
            distance_m=float(distance_m),
            speed_mps=None if speed_mps is None else float(speed_mps),
        )
        self._register(move)
        self._emit_first_frame(move, start_gate)

    def start_rotate(
        self,
        *,
        task_id: str,
        episode_id: str,
        angle_rad: float,
        start_gate: MotionStartGatePort | None = None,
    ) -> None:
        angle = float(angle_rad)
        move = _ActiveMove(
            task_id=task_id,
            episode_id=episode_id,
            action="rotate",
            angle_rad=angle,
            direction="left" if angle > 0 else "right",
        )
        self._register(move)
        self._emit_first_frame(move, start_gate)

    def validate_move(self, *, distance_m: float, speed_mps: float | None = None) -> None:
        """fake 没有单位换算；参数包线由 RuntimeGuard 负责。"""
        del distance_m, speed_mps

    def validate_rotate(self, *, angle_rad: float) -> None:
        """fake 没有物理换算；包线与非零由 RuntimeGuard 负责。"""
        del angle_rad

    def _register(self, move: _ActiveMove) -> None:
        with self._lock:
            self._moves[move.task_id] = move
            self.started.append(self._summary(move))

    def _emit_first_frame(
        self,
        move: _ActiveMove,
        start_gate: MotionStartGatePort | None,
    ) -> None:
        if start_gate is None:
            self._record_frame(move)
        else:
            # 撤销/终态之后不再落帧：RLock 下的「检查 + 写一帧」由 gate 保证。
            start_gate.emit_frame(lambda: self._record_frame(move))

    @staticmethod
    def _summary(move: _ActiveMove) -> dict[str, Any]:
        return {
            "task_id": move.task_id,
            "episode_id": move.episode_id,
            "action": move.action,
            "distance_m": move.distance_m,
            "angle_rad": move.angle_rad,
            "direction": move.direction,
            "speed_mps": move.speed_mps,
        }

    def _record_frame(self, move: _ActiveMove) -> None:
        with self._lock:
            self._active.add(move.task_id)
            self.frames.append(self._summary(move))

    def frame_count(self) -> int:
        with self._lock:
            return len(self.frames)

    def cancel(self, task_id: str) -> None:
        """丢弃动作回合的「进行中」标记；保留历史供晚到事实重放。幂等。

        仅清理进程内 fake 记录，**不是**物理停止：没有板侧下发，也不产生
        ``motion.aborted`` 事实。
        """
        with self._lock:
            self._active.discard(task_id)

    def complete(self, task_id: str | None = None) -> dict[str, Any]:
        """发出 ``motion.done`` 事实。重复调用由 Task Executive 幂等忽略。"""
        move = self._pick(task_id)
        with self._lock:
            self._active.discard(move.task_id)
        payload: dict[str, Any] = {
            "task_id": move.task_id,
            "episode_id": move.episode_id,
            "action": move.action,
            "evidence": "board_reported",
        }
        self._emit("motion.done", payload)
        self._on_motion_event("motion.done", payload)
        return payload

    def abort(
        self,
        reason: str = "board_abort",
        *,
        evidence: str = "unknown",
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """发出 ``motion.aborted`` 事实；原因决定明确终态，不产生成功结论。"""
        move = self._pick(task_id)
        with self._lock:
            self._active.discard(move.task_id)
        payload: dict[str, Any] = {
            "task_id": move.task_id,
            "episode_id": move.episode_id,
            "action": move.action,
            "reason": reason,
            "evidence": evidence,
        }
        self._emit("motion.aborted", payload)
        self._on_motion_event("motion.aborted", payload)
        return payload

    def active(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._summary(move) for task_id, move in self._moves.items() if task_id in self._active]

    def _pick(self, task_id: str | None) -> _ActiveMove:
        with self._lock:
            if task_id is not None:
                move = self._moves.get(task_id)
                if move is None:
                    raise KeyError(f"fake Motion 没有任务 {task_id} 的动作")
                return move
            if len(self._active) == 1:
                return self._moves[next(iter(self._active))]
            if not self._active:
                raise KeyError("fake Motion 没有活动动作")
            raise KeyError("fake Motion 有多个活动动作；请显式传 task_id")
