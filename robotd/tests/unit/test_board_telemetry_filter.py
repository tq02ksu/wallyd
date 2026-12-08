"""板侧遥测与公开事件的边界（GH-104）。

缺陷形状（修复前）：固件在动作开始/结束、ENA 释放计划与看门狗释放时推
``ena.changed`` / ``ena.release_scheduled``，``StopCoordinator.handle_board_event``
把它们一律 ``kernel.emit``，而 ``contracts/events.json`` 只登记了 ``device.changed``，
于是每个动作回合都抛一次 ``EventContractError``（约 749 步/m 的真机日志被堆栈刷屏）。

定案方向（#112 单协议 + #104）：板侧内部遥测**不进公开事件面**，也不加 board→public
映射层——未登记就按 ``device=esp32`` 记 debug 后丢弃，且必须留下痕迹。

本文件守三条：
1. 未登记板侧事件不产生任何公开事件，也不打 warning/堆栈；
2. 丢弃有 debug 痕迹（事件名可见），不是静默消失；
3. 已登记的板侧事件（``safety.stop_requested``）路径不受影响。
"""

from __future__ import annotations

import logging

from robotd.app import App
from robotd.config import Config
from tests.helpers import FakeBoard, FakeClock


def make_app() -> App:
    return App(Config(sim=True, serial_port=""), clock=FakeClock(), board=FakeBoard())


def test_unregistered_board_telemetry_is_not_published_as_public_event(caplog):
    app = make_app()
    app.start()
    before = len(app.kernel.recent_events(500))

    with caplog.at_level(logging.DEBUG):
        app.safety.handle_board_event("ena.changed", {"state": "released", "why": "boot"})
        app.safety.handle_board_event("ena.release_scheduled", {"in_ms": 3000, "why": "idle"})

    # 不进序号、不进日志、不进补发窗口：公开事件面没有多出任何一条。
    assert len(app.kernel.recent_events(500)) == before
    # 不再以「未登记事件」失败刷屏。
    noisy = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert not noisy, f"未登记板侧遥测不应打 warning：{[r.getMessage() for r in noisy]}"
    # 丢弃必须留痕：事件名要出现在 debug 记录里，方便现场按串口行对齐。
    traces = [
        rec.getMessage()
        for rec in caplog.records
        if rec.name == "robotd.safety" and rec.levelno == logging.DEBUG
    ]
    assert any("ena.changed" in msg for msg in traces), traces
    assert any("ena.release_scheduled" in msg for msg in traces), traces


def test_registered_board_event_still_reaches_safety_path():
    """过滤只针对未登记名：板侧 ``safety.stop_requested`` 仍要进安全编排。"""
    app = make_app()
    app.start()

    app.safety.handle_board_event(
        "safety.stop_requested",
        {"cause": "watchdog_timeout", "state": "confirmed", "detail": "板侧看门狗停机"},
    )

    stops = [ev for ev in app.kernel.recent_events(200) if ev.type == "safety.stop_requested"]
    assert stops, "已登记板侧事件被误过滤"
    assert stops[-1].payload["cause"] == "watchdog_timeout"
    assert stops[-1].payload["state"] == "confirmed"
