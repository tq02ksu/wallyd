"""GH-89：非仿真模式的串口装配、打开失败可见性与能力拒绝。"""

from __future__ import annotations

from typing import Any

import pytest

from robotd import PROTO_VERSION
from robotd.api.http import RouteContext, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.device.board_protocol import board_event_types
from tests.helpers import FakeBoard, FakeClock, fake_serial_board


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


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


def test_serial_open_failure_is_explicit_in_health_and_events():
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    seen: list = []
    app.kernel.subscribe(["device.*"], seen.append)

    def denied(_port: str, _baud: int, _timeout: float):
        raise PermissionError(13, "Permission denied")

    app.attach_serial_board(open_fn=denied)
    app.start()

    health = app.health()
    assert health["esp32"] == "error"
    assert "权限不足" in health["device_error"]
    assert [ev.type for ev in seen] == ["device.changed"]
    assert seen[0].payload == {
        "device": "esp32",
        "state": "error",
        "reason": health["device_error"],
    }
    assert app.snapshot()["mode"] == "degraded"

    with pytest.raises(RobotdError) as ei:
        _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.3}))
    assert ei.value.code is ErrorCode.UNAVAILABLE
    assert ei.value.http_status == 503
    assert ei.value.details["device_error"] == health["device_error"]
    assert app.tasks.list() == []
    assert app.kernel.last_seq == 1
    app.shutdown()


def test_pyserial_missing_is_visible_in_health(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args, **kwargs):
        if name == "serial":
            raise ImportError("No module named 'serial'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board()
    app.start()

    health = app.health()
    assert health["esp32"] == "error"
    assert "pyserial" in health["device_error"]
    app.shutdown()


def test_missing_serial_device_is_visible_in_health():
    def missing(_port: str, _baud: int, _timeout: float):
        raise FileNotFoundError(2, "No such file or directory")

    app = App(Config(sim=False, serial_port="/dev/not-there"), clock=FakeClock())
    app.attach_serial_board(open_fn=missing)
    app.start()

    health = app.health()
    assert health["esp32"] == "error"
    assert "设备不存在" in health["device_error"]
    app.shutdown()


def test_serial_hello_reads_steps_per_m_and_makes_link_ready():
    board = FakeBoard(steps_per_m=3200.0)
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=board)
    app.start()

    assert app.health()["esp32"] == "ready"
    assert app.health()["device_error"] is None
    assert board.calls[0][0] == "hello"
    assert app.steps_per_m == 3200.0
    app.shutdown()


def test_serial_hello_with_a_different_proto_version_refuses_to_start():
    """两侧同仓同刷：板子回的协议版本与本机不等时，链路必须起不来，不能带着未知协议跑。"""

    class _OldProtoBoard(FakeBoard):
        def request(self, op: str, args=None, timeout_ms: int = 500):
            self.calls.append((op, dict(args or {})))
            if op == "hello":
                return {"fw": "poc-2.1", "proto": PROTO_VERSION - 1, "steps_per_m": 3200.0}
            raise AssertionError(f"unexpected op={op}")

    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=_OldProtoBoard())
    with pytest.raises(RobotdError) as ei:
        app.start()
    assert ei.value.code is ErrorCode.BOARD
    assert ei.value.details["board_proto"] == PROTO_VERSION - 1
    assert ei.value.details["host_proto"] == PROTO_VERSION
    app.shutdown()


def test_serial_hello_without_steps_per_m_fails_explicitly():
    class _NoCalibrationBoard(FakeBoard):
        def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
            self.calls.append((op, dict(args or {})))
            if op == "hello":
                return {
                    "fw": "no-cal",
                    "proto": PROTO_VERSION,
                    "events": sorted(board_event_types()),
                }
            raise AssertionError(f"unexpected op={op}")

    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=_NoCalibrationBoard())
    with pytest.raises(RobotdError) as ei:
        app.start()
    assert ei.value.code is ErrorCode.UNAVAILABLE
    assert "steps_per_m" in ei.value.message
    app.shutdown()


def test_serial_hello_event_set_must_match_board_wire_contract():
    class _WrongEventsBoard(FakeBoard):
        def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
            self.calls.append((op, dict(args or {})))
            if op == "hello":
                return {
                    "fw": "wrong-events",
                    "proto": PROTO_VERSION,
                    "steps_per_m": 8000.0,
                    "events": ["board.motion.done"],
                }
            raise AssertionError(f"unexpected op={op}")

    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=_WrongEventsBoard())
    with pytest.raises(RobotdError) as ei:
        app.start()
    assert ei.value.code is ErrorCode.BOARD
    assert "事件集" in ei.value.message
    app.shutdown()


def test_ena_and_boot_facts_stay_private_and_do_not_raise_event_contract_error():
    board = FakeBoard()
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=board)
    app.start()
    before_seq = app.kernel.last_seq

    board.push("board.ena.changed", {"state": "engaged", "why": "motion start"})
    board.push(
        "board.boot",
        {
            "fw": "poc-2.4",
            "drive_motors": True,
            "steps_per_m": 8000.0,
            "wheelbase_mm": 120.0,
            "calib_source": "default",
        },
    )

    assert app.kernel.last_seq == before_seq
    assert [fact.type for fact in app.recent_board_facts()] == [
        "board.ena.changed",
        "board.boot",
    ]
    app.shutdown()


def test_serial_ena_replay_stays_private_through_the_real_parser():
    hello = {
        "fw": "poc-2.4",
        "proto": PROTO_VERSION,
        "steps_per_m": 8000.0,
        "events": sorted(board_event_types()),
    }
    board, fake = fake_serial_board({"hello": {"ok": True, "data": hello}})
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=board)
    app.start()
    before_seq = app.kernel.last_seq
    try:
        fake.feed_json({"ev": "board.ena.changed", "state": "engaged", "why": "motion start"})
        fake.feed_json({"ev": "board.ena.release_scheduled", "in_ms": 200, "why": "motion stop"})
        _wait_until(lambda: len(app.recent_board_facts()) == 2)
        assert app.kernel.last_seq == before_seq
        assert [fact.type for fact in app.recent_board_facts()] == [
            "board.ena.changed",
            "board.ena.release_scheduled",
        ]
    finally:
        app.shutdown()


def _wait_until(predicate, timeout: float = 2.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("等待条件超时")
