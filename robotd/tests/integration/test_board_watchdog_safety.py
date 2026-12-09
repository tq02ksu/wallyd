"""GH-108：板侧看门狗自主停机必须在 host 侧留下 safety 记录。

真机路径由两条已登记的串口推送组成（固件顺序，见 ``firmware/robot_server_v2.py``
``Motion.tick()``）：

1. ``motion.aborted{reason:"watchdog", hb_age_ms}`` —— 动作终态，只收尾动作回合；
2. ``safety.stopped{source:"board", reason:"watchdog", hb_age_ms}`` —— 安全事实，
   ``StopCoordinator`` 进入 ``confirmed``（链路仍在）或 ``unknown``（链路已断）。

本文件走 ``ScriptedBoard`` → ``App._board_event`` → ``StopCoordinator`` 的真实
入口，不另写一套安全判定。反向判据：删掉 ``safety.stopped`` 处理分支后，
``watchdog_timeout`` 不再出现在 ``safety.stop_requested``，第一个用例变红。
真机 L4（停心跳 → 板停 + host 读出 ``watchdog``）并入 #113，本文件不声明它。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from robotd.api.http import RouteContext, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.safety.causes import StopCause, StopState
from tests.helpers import FakeClock, ScriptedBoard


class _Headers:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}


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


def make_app() -> tuple[App, ScriptedBoard]:
    board = ScriptedBoard()
    app = App(
        Config(sim=False, serial_port="/dev/fake-serial", heartbeat_hz=20.0),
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


def push_action_fact(board: ScriptedBoard, event: str, **payload: Any) -> None:
    board.push(event, {"id": board.last_request_id("move"), **payload})


def last_stop_requested(app: App) -> Any:
    events = [ev for ev in app.kernel.recent_events(200) if ev.type == "safety.stop_requested"]
    assert events, "没有 safety.stop_requested 事件：板侧看门狗停机没有进入安全状态"
    return events[-1]


def push_board_watchdog(board: ScriptedBoard, hb_age_ms: Any = 300) -> None:
    """固件的两条推送，保持顺序：动作终态在前，安全事实在后。"""
    push_action_fact(board, "motion.aborted", reason="watchdog", hb_age_ms=hb_age_ms)
    board.push("safety.stopped", {"source": "board", "reason": "watchdog", "hb_age_ms": hb_age_ms})


def test_firmware_watchdog_sequence_records_confirmed_safety_stop():
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

        push_board_watchdog(board)

        stop = last_stop_requested(app)
        assert stop.payload["cause"] == StopCause.WATCHDOG_TIMEOUT.value
        assert stop.payload["state"] == StopState.CONFIRMED.value, (
            "链路仍在时，板侧主动停机是 confirmed；不得写成 requested/unknown"
        )
        assert "watchdog" in stop.payload["detail"]
        assert "hb_age_ms=300" in stop.payload["detail"], (
            "hb_age_ms 必须有明确归属：进人读的 safety detail"
        )

        # host 重新发布的是已登记形状的 safety.stopped，不夹带串口诊断字段。
        stopped = [ev for ev in app.kernel.recent_events(200) if ev.type == "safety.stopped"]
        assert stopped, "host 没有发布 safety.stopped"
        assert stopped[-1].payload["source"] == "board"
        assert stopped[-1].payload["reason"] == "watchdog"
        assert "hb_age_ms" not in stopped[-1].payload

        # 动作终态仍由 motion.aborted 收尾：不宣称目标达成，证据仍来自板侧事实。
        public = _h_task_get(_task_ctx(app, task_id))
        assert public["state"] == "cancelled"
        assert public["result"]["goal_achieved"] is None
        assert public["result"]["evidence"] == "board_reported"
        assert public["result"]["reason"] == "board_abort"

        # health / snapshot 可见：任务让出运动槽位，身体回到 idle。
        assert app.health()["mode"] == "idle"
        snapshot = app.snapshot()
        assert snapshot["mode"] == "idle"
        assert snapshot["task_id"] is None

        before = len(board.motion_frames())
        time.sleep(0.2)
        assert len(board.motion_frames()) == before, "板侧停机和 host 收尾后不得再写 move/velocity 帧"
    finally:
        app.shutdown()


def test_board_watchdog_after_link_loss_is_unknown_not_confirmed():
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

        # 断链路径不变：device.lost → request_stop(DEVICE_LOST, UNKNOWN)。
        board.lose_link()
        lost = last_stop_requested(app)
        assert lost.payload["cause"] == StopCause.DEVICE_LOST.value
        assert lost.payload["state"] == StopState.UNKNOWN.value

        board.push("safety.stopped", {"source": "board", "reason": "watchdog", "hb_age_ms": 300})

        stop = last_stop_requested(app)
        assert stop.payload["cause"] == StopCause.WATCHDOG_TIMEOUT.value
        assert stop.payload["state"] == StopState.UNKNOWN.value, (
            "链路已断时无法确认板侧停稳，只能诚实报 unknown"
        )
        assert _h_task_get(_task_ctx(app, task_id))["state"] == "cancelled"
    finally:
        app.shutdown()


def test_lone_watchdog_motion_abort_stays_an_action_fact():
    """单协议：动作事实不承担安全语义，host 不得把它升级成 safety.*。"""
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: any(op == "velocity" for op, _ in board.motion_frames()))

        push_action_fact(board, "motion.aborted", reason="watchdog", hb_age_ms=300)
        wait_until(lambda: _h_task_get(_task_ctx(app, task_id))["state"] == "cancelled")

        safety_events = [ev for ev in app.kernel.recent_events(200) if ev.type.startswith("safety.")]
        assert safety_events == [], f"motion.aborted 被当成了安全事件：{safety_events}"
        assert _h_task_get(_task_ctx(app, task_id))["result"]["goal_achieved"] is None
    finally:
        app.shutdown()


def test_untrusted_hb_age_values_are_not_spliced_into_the_safety_detail():
    app, board = make_app()
    try:
        for junk in ("300", True, -5, float("nan"), {"ms": 300}, [300]):
            board.push("safety.stopped", {"source": "board", "reason": "watchdog", "hb_age_ms": junk})
            stop = last_stop_requested(app)
            assert "hb_age_ms" not in stop.payload["detail"], (
                f"不可信的 hb_age_ms={junk!r} 被拼进了事件 detail"
            )
            assert stop.payload["state"] == StopState.CONFIRMED.value
    finally:
        app.shutdown()
