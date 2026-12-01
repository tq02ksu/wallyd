"""GH-89：串口 Motion Adapter 的纵向链（fake transport，全离线）。"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

import pytest

from robotd.api.http import RouteContext, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.safety.causes import StopCause
from tests.helpers import FakeClock


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


class _Pending:
    def __init__(
        self,
        *,
        result: dict[str, Any] | None = None,
        error: RobotdError | None = None,
        block: bool = False,
    ) -> None:
        self.result = result or {}
        self.error = error
        self.block = block
        self.released = threading.Event()

    def wait(self, timeout_ms: int = 500) -> dict[str, Any]:
        if self.block:
            assert self.released.wait(5), "测试未放行 move 应答"
        if self.error is not None:
            raise self.error
        return self.result

    def release(self) -> None:
        self.released.set()


class _ScriptedBoard:
    """带 id 应答与板侧推送的串口替身；不模拟位移。"""

    kind = "serial"

    def __init__(
        self,
        *,
        steps_per_m: float = 8000.0,
        move_error: RobotdError | None = None,
        block_move_reply: bool = False,
    ) -> None:
        self.steps_per_m = float(steps_per_m)
        self.move_error = move_error
        self.block_move_reply = block_move_reply
        self.frames: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self._handler: Callable[[str, dict[str, Any]], None] | None = None
        self._pending: _Pending | None = None
        self._lock = threading.Lock()

    def set_event_handler(self, handler: Callable[[str, dict[str, Any]], None] | None) -> None:
        self._handler = handler

    def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
        with self._lock:
            self.frames.append((op, dict(args or {})))
        if op == "hello":
            return {"fw": "scripted-2.0", "proto": 2, "steps_per_m": self.steps_per_m}
        if op == "move":
            if self.move_error is not None:
                raise self.move_error
            return {"steps": abs(int((args or {}).get("left", 0))), "eta_ms": 200}
        if op == "velocity":
            return {}
        raise AssertionError(f"unexpected request op={op}")

    def begin_request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> _Pending:
        with self._lock:
            self.frames.append((op, dict(args or {})))
        pending = _Pending(
            result={"steps": abs(int((args or {}).get("left", 0))), "eta_ms": 200},
            error=self.move_error,
            block=self.block_move_reply,
        )
        with self._lock:
            self._pending = pending
        return pending

    def release_move_reply(self) -> None:
        assert self._pending is not None
        self._pending.release()

    def notify(self, op: str, args: dict[str, Any] | None = None) -> None:
        with self._lock:
            self.frames.append((op, dict(args or {})))

    def push(self, event: str, payload: dict[str, Any]) -> None:
        assert self._handler is not None
        self._handler(event, payload)

    def lose_link(self) -> None:
        self.push("device.lost", {"device": "esp32", "reason": "device_lost"})

    def close(self) -> None:
        self.closed = True

    def motion_frames(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return [(op, dict(args)) for op, args in self.frames if op in {"move", "velocity"}]


def _ctx(app: App, body: dict[str, Any], *, headers: dict[str, str] | None = None) -> RouteContext:
    return RouteContext(
        app=app,
        method="POST",
        path="/v1/tasks",
        query={},
        params={},
        body=body,
        handler=_Headers(headers),  # type: ignore[arg-type]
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


def make_app(
    board: _ScriptedBoard | None = None, *, heartbeat_hz: float = 20.0
) -> tuple[App, _ScriptedBoard]:
    board = board or _ScriptedBoard()
    app = App(
        Config(sim=False, serial_port="/dev/fake-serial", heartbeat_hz=heartbeat_hz),
        clock=FakeClock(),
    )
    app.attach_serial_board(board=board)
    app.start()
    return app, board


def submit_move(app: App) -> str:
    return _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}))[
        "task_id"
    ]


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("等待条件超时")


def test_distance_is_converted_to_steps_and_done_keeps_goal_unknown():
    app, board = make_app()
    task_id = submit_move(app)

    wait_until(lambda: any(op == "move" for op, _ in board.motion_frames()))
    move = next(args for op, args in board.motion_frames() if op == "move")
    assert move == {"left": 2400, "right": 2400, "speed": 0.15}
    wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

    board.push("motion.done", {"steps": 2400, "ts": 123})
    wait_until(lambda: _h_task_get(_task_ctx(app, task_id))["state"] == "completed")

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["result"] == {
        "lifecycle": "completed",
        "goal_achieved": None,
        "evidence": "board_reported",
    }
    assert public["episode"]["outcome"] == "completed"

    before = len(board.motion_frames())
    time.sleep(0.2)
    assert len(board.motion_frames()) == before, "motion.done 后心跳必须停止"
    app.shutdown()


def test_omitted_speed_is_not_invented_in_the_move_frame():
    app, board = make_app()
    task_id = _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.3}))["task_id"]

    wait_until(lambda: any(op == "move" for op, _ in board.motion_frames()))
    move = next(args for op, args in board.motion_frames() if op == "move")
    assert move == {"left": 2400, "right": 2400}
    assert _h_task_get(_task_ctx(app, task_id))["state"] == "running"
    app.shutdown()


def test_sub_step_distance_is_rejected_before_task_creation():
    app, board = make_app()
    before = app.kernel.last_seq

    with pytest.raises(RobotdError) as ei:
        _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.00001}))

    assert ei.value.code is ErrorCode.VALIDATION
    assert ei.value.details["field"] == "distance_m"
    assert app.tasks.list() == []
    assert app.kernel.last_seq == before
    assert [op for op, _ in board.frames if op != "hello"] == []
    app.shutdown()


def test_stop_mid_motion_stops_heartbeat_and_repeated_stop_is_idempotent():
    app, board = make_app()
    task_id = submit_move(app)
    wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

    result = app.safety.request_stop(cause=StopCause.USER_VOICE)
    assert result["state"] == "requested"
    assert result["board_ack"] is None

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "cancelled"
    assert public["result"]["lifecycle"] == "interrupted"
    assert public["result"]["goal_achieved"] is None

    before = len(board.motion_frames())
    time.sleep(0.2)
    assert len(board.motion_frames()) == before, "stop 后不得再写 move/velocity 帧"

    again = app.safety.request_stop(cause=StopCause.USER_VOICE)
    assert again["state"] == "requested"
    assert again["board_ack"] is None
    assert _h_task_get(_task_ctx(app, task_id)) == public

    seq = app.kernel.last_seq
    board.push("motion.done", {"steps": 2400})
    assert app.kernel.last_seq == seq + 1  # 晚到事实进日志，但不改写终态
    assert _h_task_get(_task_ctx(app, task_id)) == public
    time.sleep(0.1)
    assert len(board.motion_frames()) == before
    app.shutdown()


def test_move_without_board_reply_fails_task_without_goal_or_confirmation():
    board = _ScriptedBoard(move_error=RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时"))
    app, board = make_app(board)

    with pytest.raises(RobotdError) as ei:
        submit_move(app)
    assert ei.value.code is ErrorCode.TIMEOUT

    tasks = app.tasks.list()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.state.value == "failed"
    assert task.result is not None
    assert task.result.goal_achieved is None
    assert task.result.evidence == "unknown"
    assert task.result.error is not None and task.result.error.code == "E_TIMEOUT"
    assert app.snapshot()["task_id"] is None
    assert [op for op, _ in board.motion_frames()] == ["move"]
    app.shutdown()


def test_move_link_failure_maps_to_lost_link_event_and_no_goal():
    board = _ScriptedBoard(move_error=RobotdError(ErrorCode.LINK, "串口链路丢失"))
    app, board = make_app(board)

    with pytest.raises(RobotdError) as ei:
        submit_move(app)
    assert ei.value.code is ErrorCode.LINK

    task = app.tasks.list()[0]
    assert task.state.value == "failed"
    assert task.result is not None
    assert task.result.reason == "link_lost"
    assert task.result.goal_achieved is None
    assert task.result.error is not None and task.result.error.code == "E_LINK"
    failed_events = [ev for ev in app.kernel.recent_events(50) if ev.type == "task.failed"]
    assert failed_events[-1].payload["reason"] == "lost_link"
    app.shutdown()


def test_stop_does_not_wait_for_a_blocked_move_reply():
    board = _ScriptedBoard(block_move_reply=True)
    app, board = make_app(board)
    submitted: dict[str, Any] = {}

    def submit_thread() -> None:
        try:
            submitted["task_id"] = submit_move(app)
        except Exception as exc:  # noqa: BLE001 - 失败会在断言里暴露
            submitted["error"] = exc

    thread = threading.Thread(target=submit_thread, daemon=True)
    thread.start()
    wait_until(lambda: any(op == "move" for op, _ in board.motion_frames()))

    started = time.monotonic()
    result = app.safety.request_stop(cause=StopCause.USER_VOICE)
    elapsed = time.monotonic() - started
    assert elapsed < 1.0, f"stop 被阻塞的 move 应答拖住了 {elapsed:.3f}s"
    assert result["state"] == "requested"
    assert any(op == "stop" for op, _ in board.frames)

    board.release_move_reply()
    thread.join(5)
    assert not thread.is_alive()
    task_id = submitted["task_id"]
    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "cancelled"
    assert public["result"]["goal_achieved"] is None
    time.sleep(0.1)
    assert [op for op, _ in board.motion_frames()] == ["move"]
    app.shutdown()


def test_board_abort_enters_task_executive_not_device_terminal():
    app, board = make_app()
    task_id = submit_move(app)

    board.push("motion.aborted", {"reason": "watchdog", "hb_age_ms": 300})
    wait_until(lambda: _h_task_get(_task_ctx(app, task_id))["state"] == "cancelled")

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["result"]["lifecycle"] == "interrupted"
    assert public["result"]["goal_achieved"] is None
    assert public["result"]["reason"] == "board_abort"
    assert public["episode"]["outcome"] == "interrupted"
    app.shutdown()


def test_link_loss_mid_motion_has_no_confirmed_or_goal_claim():
    app, board = make_app()
    task_id = submit_move(app)
    wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

    board.lose_link()
    wait_until(lambda: _h_task_get(_task_ctx(app, task_id))["state"] == "cancelled")

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["result"]["lifecycle"] == "interrupted"
    assert public["result"]["goal_achieved"] is None
    assert public["result"]["evidence"] == "unknown"
    assert public["episode"]["outcome"] == "interrupted"

    stop_events = [ev for ev in app.kernel.recent_events(100) if ev.type == "safety.stop_requested"]
    assert stop_events[-1].payload["cause"] == "device_lost"
    assert stop_events[-1].payload["state"] == "unknown"
    assert "confirmed" not in stop_events[-1].payload.values()

    before = len(board.motion_frames())
    time.sleep(0.2)
    assert len(board.motion_frames()) == before
    app.shutdown()
