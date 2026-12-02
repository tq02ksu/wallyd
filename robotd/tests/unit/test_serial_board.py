"""GH-89：串口适配的打开失败、帧格式、应答关联与断链证据（全离线）。"""

from __future__ import annotations

import json
import sys
import time
import types

import pytest

from robotd import PROTO_VERSION
from robotd.core.errors import ErrorCode, RobotdError
from robotd.device.serial import SerialBoard, encode_request, encode_stop
from robotd.interfaces.ports import BoardEvent, BoardLinkLost
from tests.helpers import FakeSerial, fake_serial_board


@pytest.fixture()
def pyserial_present(monkeypatch):
    """在没装 pyserial 的环境里也走到设备检查这一层，验证可读的开错原因。"""

    class _InspectOnlySerial:
        def __init__(self, port: str, **_kwargs) -> None:
            with open(port, "rb"):
                pass
            raise AssertionError("这组用例只应打开失败，不应真的打开设备")

    module = types.ModuleType("serial")
    module.Serial = _InspectOnlySerial  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "serial", module)
    return module


def test_missing_device_is_reported_explicitly(pyserial_present):
    with pytest.raises(RobotdError) as ei:
        SerialBoard("/definitely/not/a/serial/port", 115200)
    err = ei.value
    assert err.code is ErrorCode.UNAVAILABLE
    assert err.http_status == 503
    assert "设备不存在" in err.message, err.message
    assert err.details["port"] == "/definitely/not/a/serial/port"


def test_path_that_is_not_a_device_is_reported_explicitly(tmp_path, pyserial_present):
    with pytest.raises(RobotdError) as ei:
        SerialBoard(str(tmp_path), 115200)
    assert ei.value.code is ErrorCode.UNAVAILABLE
    assert "不是串口设备" in ei.value.message, ei.value.message


def test_permission_denied_is_reported_explicitly():
    def denied(_port: str, _baud: int, _timeout: float) -> FakeSerial:
        raise PermissionError(13, "Permission denied")

    with pytest.raises(RobotdError) as ei:
        SerialBoard("/dev/fake-serial", 115200, open_fn=denied)
    assert ei.value.code is ErrorCode.UNAVAILABLE
    assert "权限不足" in ei.value.message


def test_pyserial_missing_is_an_explicit_unavailable(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args, **kwargs):
        if name == "serial":
            raise ImportError("No module named 'serial'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RobotdError) as ei:
        SerialBoard("/dev/fake-serial", 115200)
    assert ei.value.code is ErrorCode.UNAVAILABLE
    assert "pyserial" in ei.value.message


def test_move_frame_is_json_lines_with_monotonic_id():
    board, fake = fake_serial_board()
    try:
        board.request("hello", {"proto": PROTO_VERSION})
        board.request("move", {"left": 2400, "right": 2400, "speed": 0.15})
    finally:
        board.close()
    ids = [json.loads(raw)["id"] for raw in fake.writes]
    assert ids == [1, 2], fake.writes
    assert fake.writes[1] == b'{"id":2,"op":"move","args":{"left":2400,"right":2400,"speed":0.15}}\n'


def test_begin_request_writes_under_gate_and_waits_outside():
    board, fake = fake_serial_board()
    try:
        pending = board.begin_request("move", {"left": 2400, "right": 2400, "speed": 0.15})
        # 写入已经发生，等待应答由调用方在 gate 外完成。
        assert fake.writes == [b'{"id":1,"op":"move","args":{"left":2400,"right":2400,"speed":0.15}}\n']
        assert pending.wait(500) == {}
    finally:
        board.close()


def test_board_error_reply_maps_to_robotd_code():
    board, _fake = fake_serial_board(
        {"move": {"ok": False, "err": {"code": "E_BUSY", "msg": "motion task running"}}}
    )
    try:
        with pytest.raises(RobotdError) as ei:
            board.request("move", {"left": 2400, "right": 2400, "speed": 0.15})
    finally:
        board.close()
    assert ei.value.code is ErrorCode.BUSY
    assert ei.value.details["board_code"] == "E_BUSY"


def test_request_timeout_is_reported_not_swallowed():
    fake = FakeSerial()  # 不回任何应答
    board = SerialBoard("/dev/fake-serial", 115200, open_fn=lambda *_: fake, timeout_s=0.01)
    try:
        with pytest.raises(RobotdError) as ei:
            board.request("move", {"left": 2400, "right": 2400}, timeout_ms=50)
    finally:
        board.close()
    assert ei.value.code is ErrorCode.TIMEOUT
    assert ei.value.details["op"] == "move"


def test_stop_frame_has_no_id_and_nothing_is_written_after_close():
    board, fake = fake_serial_board()
    board.request("hello", {"proto": PROTO_VERSION})
    before = len(fake.writes)
    board.notify("stop")
    assert fake.writes[before:] == [b'{"op":"stop"}\n']
    board.close()
    assert len(fake.writes) == before + 1


def test_encoder_is_the_single_frame_source():
    assert encode_request(7, "move", {"left": 2400, "right": 2400, "speed": 0.15}) == (
        b'{"id":7,"op":"move","args":{"left":2400,"right":2400,"speed":0.15}}\n'
    )
    assert encode_stop() == b'{"op":"stop"}\n'


def test_push_events_reach_the_callback():
    seen: list[BoardEvent] = []
    board, fake = fake_serial_board()
    board.set_event_handler(seen.append)
    fake.feed_json({"ev": "board.motion.done", "command_id": 7, "steps": 2400})
    _wait_until(lambda: seen)
    board.close()
    assert seen == [BoardEvent("board.motion.done", {"command_id": 7, "steps": 2400})], seen


def test_unregistered_or_malformed_board_event_is_logged_and_not_delivered(caplog):
    seen: list[BoardEvent] = []
    board, fake = fake_serial_board()
    board.set_event_handler(seen.append)
    try:
        fake.feed_json({"ev": "ena.changed", "state": "engaged"})
        fake.feed_json({"ev": "board.motion.done", "steps": 2400, "id": 7})
        _wait_until(lambda: len(caplog.records) >= 2)
    finally:
        board.close()
    assert seen == []
    assert "未登记" in caplog.text
    assert "未声明字段" in caplog.text


def test_read_failure_marks_device_lost_once_and_fails_pending_requests():
    seen: list[BoardLinkLost] = []
    fake = FakeSerial()
    board = SerialBoard("/dev/fake-serial", 115200, open_fn=lambda *_: fake, timeout_s=0.01)
    board.set_event_handler(seen.append)
    fake.read_error = OSError("device disappeared")
    with pytest.raises(RobotdError) as ei:
        board.request("move", {"left": 2400, "right": 2400}, timeout_ms=500)
    board.close()
    assert ei.value.code is ErrorCode.LINK
    assert len(seen) == 1 and isinstance(seen[0], BoardLinkLost), seen


def test_write_failure_marks_lost_without_holding_the_write_lock():
    seen: list[BoardLinkLost] = []
    fake = FakeSerial()
    fake.write_error = OSError("device disappeared")
    board = SerialBoard("/dev/fake-serial", 115200, open_fn=lambda *_: fake, timeout_s=0.01)

    def handler(event: BoardLinkLost) -> None:
        seen.append(event)
        # 停止路径可能在 device.lost 处理器里再写一帧；不能在写锁内死锁。
        board.notify("stop")

    board.set_event_handler(handler)
    with pytest.raises(RobotdError) as ei:
        board.request("hello", {"proto": PROTO_VERSION})
    board.close()
    assert ei.value.code is ErrorCode.LINK
    assert len(seen) == 1 and isinstance(seen[0], BoardLinkLost), seen


def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("等待条件超时")
