"""Fake Motion：离线纵向链的动作事实来源（GH-86）。

它不是运动控制实现，也不碰真实串口/板卡。只在 ``--sim`` 装配，由测试或
仿真入口显式驱动：

- ``start(...)`` 记住当前动作回合；
- ``complete()`` 先发出 ``motion.done`` 事实，再交给 Task Executive 收尾；
- ``abort(reason, evidence)`` 发出 ``motion.aborted`` 事实。

事实事件本身不修改任务状态（``no_state``）；终态由 Task Executive 在消费事实
后的单次提交里落账。这样「动作结束」和「任务终态」不会混在一个状态层。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

log = logging.getLogger("robotd.motion.fake")


@dataclass(frozen=True)
class _ActiveMove:
    task_id: str
    episode_id: str
    action: str
    distance_m: float
    speed_mps: float | None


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
        self._active: dict[str, _ActiveMove] = {}

    def start(
        self,
        *,
        task_id: str,
        episode_id: str,
        action: str = "move_distance",
        distance_m: float,
        speed_mps: float | None = None,
    ) -> None:
        with self._lock:
            self._active[task_id] = _ActiveMove(
                task_id=task_id,
                episode_id=episode_id,
                action=action,
                distance_m=float(distance_m),
                speed_mps=None if speed_mps is None else float(speed_mps),
            )

    def complete(self, task_id: str | None = None) -> dict[str, Any]:
        """发出 ``motion.done`` 事实。重复调用由 Task Executive 幂等忽略。"""
        move = self._pick(task_id)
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
            return [
                {
                    "task_id": move.task_id,
                    "episode_id": move.episode_id,
                    "action": move.action,
                    "distance_m": move.distance_m,
                    "speed_mps": move.speed_mps,
                }
                for move in self._active.values()
            ]

    def _pick(self, task_id: str | None) -> _ActiveMove:
        with self._lock:
            if task_id is not None:
                move = self._active.get(task_id)
                if move is None:
                    raise KeyError(f"fake Motion 没有任务 {task_id} 的动作")
                return move
            if len(self._active) == 1:
                return next(iter(self._active.values()))
            if not self._active:
                raise KeyError("fake Motion 没有活动动作")
            raise KeyError("fake Motion 有多个活动动作；请显式传 task_id")
