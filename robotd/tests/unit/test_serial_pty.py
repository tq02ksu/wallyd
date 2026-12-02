"""GH-89：真 pyserial + POSIX tty 的 hello → move(steps) → 心跳 → stop 字节链。"""

from __future__ import annotations

import os
import time

import pytest

from robotd.api.http import RouteContext, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.device.serial import SerialBoard
from tests.helpers import PseudoBoard

pytest.importorskip("serial")
pytestmark = pytest.mark.skipif(not hasattr(os, "openpty"), reason="需要 POSIX pty")


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


def _ctx(app: App, body: dict) -> RouteContext:
    return RouteContext(
        app=app,
        method="POST",
        path="/v1/tasks",
        query={},
        params={},
        body=body,
        handler=_Headers(),  # type: ignore[arg-type]
    )


def _task_ctx(app: App, task_id: str) -> RouteContext:
    return RouteContext(
        app=app,
        method="GET",
        path=f"/v1/tasks/{task_id}",
        query={},
        params={"task_id": task_id},
        body={},
        handler=_Headers(),  # type: ignore[arg-type]
    )


def test_real_serial_round_trip_writes_steps_heartbeat_and_stop_last():
    board_side = PseudoBoard(steps_per_m=8000.0)
    app = App(
        Config(sim=False, serial_port=board_side.path, heartbeat_hz=20.0),
        clock=None,
    )
    app.attach_serial_board(board=SerialBoard(board_side.path, 115200, timeout_s=0.05))
    app.start()
    try:
        task_id = _h_task_submit(
            _ctx(app, {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15})
        )["task_id"]

        assert board_side.wait_for(lambda cmds: any(c.get("op") == "move" for c in cmds))
        move = next(c for c in board_side.received if c.get("op") == "move")
        assert move["args"] == {"left": 2400, "right": 2400, "speed": 0.15}, move
        assert board_side.wait_for(lambda cmds: any(c.get("op") == "velocity" for c in cmds))

        board_side.push("board.ena.changed", {"state": "engaged", "why": "motion start"})
        board_side.push("board.ena.release_scheduled", {"in_ms": 200, "why": "motion stop"})
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            facts = [fact.type for fact in app.recent_board_facts()]
            if facts == ["board.ena.changed", "board.ena.release_scheduled"]:
                break
            time.sleep(0.01)
        assert [fact.type for fact in app.recent_board_facts()] == [
            "board.ena.changed",
            "board.ena.release_scheduled",
        ]

        # 板侧动作事实回带发起它的命令 id；这里回填 move 的 id。
        board_side.push("board.motion.done", {"command_id": move["id"], "steps": 2400})
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if _h_task_get(_task_ctx(app, task_id))["state"] == "completed":
                break
            time.sleep(0.01)
        public = _h_task_get(_task_ctx(app, task_id))
        assert public["state"] == "completed"
        assert public["result"]["goal_achieved"] is None

        app.safety.request_stop()
        assert board_side.wait_for(lambda cmds: bool(cmds) and cmds[-1] == {"op": "stop"})
        count = len(board_side.received)
        time.sleep(0.2)
        assert len(board_side.received) == count, board_side.received[count:]
    finally:
        app.shutdown()
        board_side.close()
