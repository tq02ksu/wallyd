"""打开真串口后必须显式拉低 DTR/RTS（本板任一为高都会把 ESP32 按在复位态）。"""

from __future__ import annotations

import sys
import types

from robotd.device.serial import _open_pyserial


class _FakeSerial:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        # pyserial 的默认状态：调用方没有显式改过时，这里应保持 True。
        self.dtr = True
        self.rts = True

    def readline(self):
        return b""

    def reset_input_buffer(self):
        return None


def test_open_pyserial_pulls_dtr_and_rts_low(monkeypatch):
    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=_FakeSerial))

    ser = _open_pyserial("/dev/fake-uart", 115200, 0.3, boot_wait_s=0)

    assert ser.kwargs["port"] == "/dev/fake-uart"
    assert ser.kwargs["baudrate"] == 115200
    assert ser.dtr is False
    assert ser.rts is False
