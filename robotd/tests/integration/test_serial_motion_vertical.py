"""GH-89：串口 Motion Adapter 的纵向链（fake transport，全离线）。"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable

import pytest

from robotd.api.http import RouteContext, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.safety.causes import StopCause
from tests.helpers import FakeClock, ScriptedBoard


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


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


def make_app(board: ScriptedBoard | None = None, *, heartbeat_hz: float = 20.0) -> tuple[App, ScriptedBoard]:
    board = board or ScriptedBoard()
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


def push_motion(board: ScriptedBoard, event: str, **payload: Any) -> None:
    """扮演 FW ``poc-2.2`` 起的板侧：动作事实带回发起该动作的命令 id。"""
    board.push(event, {"id": board.last_request_id("move"), **payload})


def test_distance_is_converted_to_steps_and_done_keeps_goal_unknown():
    app, board = make_app()
    task_id = submit_move(app)

    wait_until(lambda: any(op == "move" for op, _ in board.motion_frames()))
    move = next(args for op, args in board.motion_frames() if op == "move")
    assert move == {"left": 2400, "right": 2400, "speed": 0.15}
    wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

    push_motion(board, "motion.done", steps=2400, ts=123)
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

    # 晚到事实带 id → 只落回**它自己的**已终结回合：进日志、由 first_terminal_wins
    # 忽略，不改终态。
    seq = app.kernel.last_seq
    push_motion(board, "motion.done", steps=2400)
    assert app.kernel.last_seq == seq + 1
    assert _h_task_get(_task_ctx(app, task_id)) == public

    # 晚到事实**没有** id（FW < poc-2.2）→ 没有进行中的回合可匹配，一律丢弃：
    # 宁可少记一条事实，也不能按「最近一次动作」把它记到别的任务上（GH-98）。
    seq = app.kernel.last_seq
    board.push("motion.done", {"steps": 2400})
    assert app.kernel.last_seq == seq, "无 id 的晚到事实不得被猜成任何回合"
    assert _h_task_get(_task_ctx(app, task_id)) == public

    time.sleep(0.1)
    assert len(board.motion_frames()) == before
    app.shutdown()


def test_move_without_board_reply_fails_task_without_goal_or_confirmation():
    board = ScriptedBoard(move_error=RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时"))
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
    board = ScriptedBoard(move_error=RobotdError(ErrorCode.LINK, "串口链路丢失"))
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
    board = ScriptedBoard(block_move_reply=True)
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

    push_motion(board, "motion.aborted", reason="watchdog", hb_age_ms=300)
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


def _utter(app: App, utterance_id: str, text: str) -> None:
    app.audio.handle_bridge_event({"ev": "ready", "utterance_id": utterance_id, "locale": "zh_CN"})
    app.audio.handle_bridge_event({"ev": "final", "utterance_id": utterance_id, "text": text})


def test_voice_rotate_maps_to_the_board_rotate_op_with_a_signed_step_count():
    """GH-114：typed rotate → 板侧 `rotate` op；左转是逆时针（theta 正），
    板侧 `rotate` 以正 steps 表示左轮前进/右轮后退（顺时针），因此左转下发负 steps。"""
    app, board = make_app()
    try:
        _utter(app, "utt-rotate-left", "向左转 90 度")
        wait_until(lambda: any(op == "rotate" for op, _ in board.frames))

        # wheelbase 120 mm、steps_per_m 8000：90° 的每轮弧长 = (π/2)·0.06 m → 754 步。
        assert board.op_frames("rotate") == [{"steps": -754}]
        task = app.tasks.list()[0]
        assert app.kernel.read(lambda state: state.episodes[task.episode_id].action) == "rotate"

        board.push("motion.done", {"id": board.last_request_id("rotate"), "steps": 754})
        wait_until(lambda: _h_task_get(_task_ctx(app, task.task_id))["state"] == "completed")

        public = _h_task_get(_task_ctx(app, task.task_id))
        assert public["episode"]["action"] == "rotate"
        assert public["result"] == {
            "lifecycle": "completed",
            "goal_achieved": None,
            "evidence": "board_reported",
        }
    finally:
        app.shutdown()


def test_voice_right_turn_uses_positive_board_rotate_steps():
    app, board = make_app()
    try:
        _utter(app, "utt-rotate-right", "右转 90 度")
        wait_until(lambda: any(op == "rotate" for op, _ in board.frames))
        assert board.op_frames("rotate") == [{"steps": 754}]
    finally:
        app.shutdown()


def test_rotate_without_wheelbase_is_rejected_before_task_creation():
    board = ScriptedBoard(wheelbase_mm=None)
    app, board = make_app(board)
    before = app.kernel.last_seq
    try:
        with pytest.raises(RobotdError) as ei:
            app.tasks.submit_rotate(math.pi / 2)
        assert ei.value.code is ErrorCode.UNAVAILABLE
        assert ei.value.details["field"] == "wheelbase_mm"
        assert app.tasks.list() == []
        assert app.kernel.last_seq == before
        assert board.op_frames("rotate") == []
    finally:
        app.shutdown()
