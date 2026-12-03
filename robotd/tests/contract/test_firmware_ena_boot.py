"""GH-110：固件启动完成必须立即脱机，不能等 30 s 或 host 指令。

本批 TB6600 的 ENA 是「悬空 = 使能、拉低 = 脱机」。固件启动时引脚默认高阻，
若不在 boot 路径主动拉低，电机会持续吃保持电流。这条是源码形状门禁：
MicroPython 入口脚本在 CPython 里 import 不了，行为只能由真机验证（L4）。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIRMWARE = ROOT / "firmware" / "robot_server_v2.py"


def test_boot_path_releases_ena():
    text = FIRMWARE.read_text(encoding="utf-8")
    assert "ENA_RELEASE_ON_BOOT = True" in text
    assert 'ena_set(False, "boot")' in text


def test_boot_release_happens_after_the_boot_event():
    """先报 boot，再报 ena.changed，host 才能按顺序解释启动状态。"""
    text = FIRMWARE.read_text(encoding="utf-8")
    boot = text.index('event("boot"')
    release = text.index('ena_set(False, "boot")')
    assert boot < release
