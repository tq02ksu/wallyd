"""GH-87：Runtime Guard + base_motion 仲裁的执行治理纵向链（fake-only）。

所有行为测试都经 Task Executive / HTTP handler / Safety Stop，不直接调用
``ResourceArbiter.admit`` 来断言系统行为。证据是 fake transport 的帧数、任务
权威记录、``event_seq`` 与 ``safety.stop_requested`` payload。
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from robotd import PROTO_VERSION
from robotd.api.http import RouteContext, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.core.state import BASE_MOTION
from robotd.core.types import TaskState
from robotd.device.board_protocol import board_event_types
from robotd.device.sim import SimBoard
from robotd.safety.causes import StopCause
from tests.helpers import FakeBoard, FakeClock


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


class _BlockingStopBoard:
    """hello 可用，但 ``notify('stop')`` 会阻塞，用来把 stop 作用域撑开。"""

    kind = "sim"

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
        self.calls.append(op)
        if op == "hello":
            return {
                "fw": "sim-blocking-stop",
                "proto": PROTO_VERSION,
                "events": sorted(board_event_types()),
            }
        raise AssertionError(f"unexpected request op={op}")

    def notify(self, op: str, args: dict[str, Any] | None = None) -> None:
        self.calls.append(op)
        if op == "stop":
            self.entered.set()
            assert self.release.wait(5), "测试未放行 board stop"

    def close(self) -> None:
        return None


def _ctx(app: App, body: dict[str, Any]) -> RouteContext:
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


def make_app(*, board: Any = None, link: bool = True) -> App:
    """``link=True`` 用 FakeBoard 完成 hello；``False`` 保持链路未就绪。"""
    if link:
        app = App(
            Config(sim=True, serial_port=""),
            clock=FakeClock(),
            board=board if board is not None else FakeBoard(),
        )
    else:
        app = App(Config(sim=True, serial_port=""), clock=FakeClock(), board=None)
    app.start()
    return app


def submit_move(app: App, **overrides: Any) -> str:
    body = {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}
    body.update(overrides)
    return _h_task_submit(_ctx(app, body))["task_id"]


def base_motion_owner(app: App) -> str | None:
    return app.kernel.read(lambda state: state.resources.get(BASE_MOTION))


def last_stop_requested(app: App):
    events = [ev for ev in app.kernel.recent_events(200) if ev.type == "safety.stop_requested"]
    assert events, "没有 safety.stop_requested 事件"
    return events[-1]


# ---------------------------------------------------------------- 参数 / 链路
def test_out_of_envelope_distance_is_rejected_with_zero_frames():
    app = make_app()
    before = app.kernel.last_seq

    with pytest.raises(RobotdError) as excinfo:
        submit_move(app, distance_m=2.0)

    assert excinfo.value.code is ErrorCode.VALIDATION
    assert excinfo.value.http_status == 400
    assert excinfo.value.details["field"] == "distance_m"
    assert app.tasks.list() == []
    assert app.fake_motion.started == []
    assert app.fake_motion.frame_count() == 0
    assert app.kernel.last_seq == before
    app.shutdown()


def test_out_of_envelope_speed_is_rejected_with_zero_frames():
    app = make_app()
    before = app.kernel.last_seq

    with pytest.raises(RobotdError) as excinfo:
        submit_move(app, speed_mps=0.6)

    assert excinfo.value.code is ErrorCode.VALIDATION
    assert excinfo.value.details["field"] == "speed_mps"
    assert app.tasks.list() == []
    assert app.fake_motion.frame_count() == 0
    assert app.kernel.last_seq == before
    app.shutdown()


def test_unitless_distance_is_rejected_with_zero_frames():
    app = make_app()
    before = app.kernel.last_seq

    with pytest.raises(RobotdError) as excinfo:
        _h_task_submit(_ctx(app, {"action": "move_distance", "distance": 0.3}))

    assert excinfo.value.code is ErrorCode.VALIDATION
    assert app.tasks.list() == []
    assert app.fake_motion.frame_count() == 0
    assert app.kernel.last_seq == before
    app.shutdown()


def test_link_not_ready_is_rejected_with_zero_frames():
    app = make_app(link=False)
    before = app.kernel.last_seq

    with pytest.raises(RobotdError) as excinfo:
        submit_move(app)

    assert excinfo.value.code is ErrorCode.LINK
    assert excinfo.value.http_status == 503
    assert app.tasks.list() == []
    assert app.fake_motion.frame_count() == 0
    assert app.kernel.last_seq == before
    app.shutdown()


# ---------------------------------------------------------------- base_motion
def test_two_motion_tasks_compete_for_base_motion_and_terminal_release_admits():
    app = make_app()
    first = submit_move(app)
    assert base_motion_owner(app) == first
    frames_after_first = app.fake_motion.frame_count()
    assert frames_after_first == 1

    with pytest.raises(RobotdError) as excinfo:
        submit_move(app)

    assert excinfo.value.code is ErrorCode.BUSY
    assert excinfo.value.http_status == 409
    assert len(app.tasks.list()) == 1
    assert app.fake_motion.frame_count() == frames_after_first

    app.fake_motion.complete(first)
    assert base_motion_owner(app) is None

    second = submit_move(app)
    assert base_motion_owner(app) == second
    assert app.tasks.get(second).state is TaskState.RUNNING
    app.shutdown()


def test_aborted_terminal_also_releases_base_motion():
    app = make_app()
    first = submit_move(app)

    app.fake_motion.abort("fault", task_id=first)

    assert app.tasks.get(first).state is TaskState.FAILED
    assert base_motion_owner(app) is None
    second = submit_move(app)
    assert base_motion_owner(app) == second
    app.shutdown()


# ---------------------------------------------------------------- stop
def test_stop_is_idempotent_and_writes_no_new_frames_after_stop():
    app = make_app()
    task_id = submit_move(app)
    frames_while_running = app.fake_motion.frame_count()
    assert frames_while_running == 1
    seen: list = []
    app.kernel.subscribe(["task.*"], seen.append)

    app.safety.request_stop(cause=StopCause.USER_VOICE)

    cancelled = _h_task_get(_task_ctx(app, task_id))
    assert cancelled["state"] == "cancelled"
    assert cancelled["result"]["lifecycle"] == "interrupted"
    assert base_motion_owner(app) is None
    assert app.fake_motion.frame_count() == frames_while_running
    assert [event.type for event in seen].count("task.cancelled") == 1

    app.safety.request_stop(cause=StopCause.USER_VOICE)

    assert app.fake_motion.frame_count() == frames_while_running
    assert [event.type for event in seen].count("task.cancelled") == 1
    assert _h_task_get(_task_ctx(app, task_id)) == cancelled

    # 晚到事实仍可重放，但不是运动帧，也不得改写终态。
    app.fake_motion.complete(task_id)
    assert app.fake_motion.frame_count() == frames_while_running
    assert _h_task_get(_task_ctx(app, task_id)) == cancelled
    app.shutdown()


def test_stop_releases_base_motion_and_allows_a_new_task():
    """Safety Stop 只终结当时在跑的任务，不是永久 latch：资源释放后新任务可受理。"""
    app = make_app()
    first = submit_move(app)
    assert app.fake_motion.frame_count() == 1

    app.safety.request_stop(cause=StopCause.USER_VOICE)

    assert app.tasks.get(first).state is TaskState.CANCELLED
    assert base_motion_owner(app) is None
    assert app.fake_motion.frame_count() == 1

    second = submit_move(app)
    assert base_motion_owner(app) == second
    assert app.tasks.get(second).state is TaskState.RUNNING
    assert app.fake_motion.frame_count() == 2
    app.shutdown()


def test_submit_during_safety_stop_is_rejected_and_allowed_after():
    """stop 是受理屏障：停止作用域内新运动返回 409/E_STATE，作用域结束后恢复受理。"""
    board = _BlockingStopBoard()
    app = make_app(board=board)
    stop_done = threading.Event()

    def stop_thread() -> None:
        app.safety.request_stop(cause=StopCause.USER_VOICE)
        stop_done.set()

    stopper = threading.Thread(target=stop_thread, daemon=True)
    stopper.start()
    assert board.entered.wait(3), "stop 没有到达板侧写入"
    before = app.kernel.last_seq
    try:
        with pytest.raises(RobotdError) as excinfo:
            submit_move(app)
        assert excinfo.value.code is ErrorCode.STATE
        assert excinfo.value.http_status == 409
        assert app.tasks.list() == []
        assert app.fake_motion.frame_count() == 0
        assert app.kernel.last_seq == before
    finally:
        board.release.set()
        stopper.join(5)

    assert not stopper.is_alive() and stop_done.is_set()
    # 停止作用域已关闭：新任务重新可按规则受理（stop 不是永久 latch）。
    task_id = submit_move(app)
    assert app.tasks.get(task_id).state is TaskState.RUNNING
    assert app.fake_motion.frame_count() == 1
    app.shutdown()


def test_write_success_is_requested_not_confirmed():
    app = make_app(board=FakeBoard())
    result = app.safety.request_stop(cause=StopCause.USER_STOP_API)

    # 无 request id 的写成功没有可匹配的板侧应答：状态最高 requested。
    assert result["board_ack"] is None
    assert result["state"] == "requested"
    event = last_stop_requested(app)
    assert event.payload["cause"] == StopCause.USER_STOP_API.value
    assert event.payload["state"] == "requested"
    app.shutdown()


def test_write_failure_is_unknown_never_confirmed():
    app = make_app(board=FakeBoard(fail_stop=True))
    result = app.safety.request_stop()

    assert result["board_ack"] is False
    assert result["state"] == "unknown"
    assert last_stop_requested(app).payload["state"] == "unknown"
    app.shutdown()


def test_board_reported_stop_is_confirmed_by_the_board_not_the_write():
    app = App(Config(sim=True, serial_port=""), clock=FakeClock())
    board = SimBoard()
    app.attach_sim_board(board)
    app.start()

    board.sim_board_stop("watchdog")

    event = last_stop_requested(app)
    assert event.payload["cause"] == StopCause.WATCHDOG_TIMEOUT.value
    assert event.payload["state"] == "confirmed"
    app.shutdown()
