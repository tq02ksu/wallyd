"""固件与板侧 wire contract 的源码形状门禁。

``firmware/robot_server_v2.py`` 是 MicroPython 入口脚本，CPython 里不能 import。
本文件只做两件事：

1. 固件所有 ``event("...")`` 字面量必须与 ``contracts/board-wire.json`` 精确一致；
2. 动作事实必须经 ``fact_fields()`` 回填 ``command_id``，且无 id 时省略而不是写 null。

源码门禁不等于烧录证据；真板结果仍由 ``eval/m0-real-*`` 记录。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIRMWARE = ROOT / "firmware" / "robot_server_v2.py"
BOARD_WIRE = ROOT / "contracts" / "board-wire.json"

_MOTION_FACT_EVENTS = {"board.motion.done", "board.motion.aborted", "board.motion.progress"}


def contract_events() -> set[str]:
    return {event["type"] for event in json.loads(BOARD_WIRE.read_text(encoding="utf-8"))["events"]}


def emitted_events() -> list[tuple[str, ast.Call]]:
    tree = ast.parse(FIRMWARE.read_text(encoding="utf-8"), filename=str(FIRMWARE))
    found: list[tuple[str, ast.Call]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Name) or func.id != "event" or not node.args:
            continue
        first = node.args[0]
        assert isinstance(first, ast.Constant) and isinstance(first.value, str), (
            "固件 event() 的首参必须是字符串字面量，才能被 contract 门禁枚举"
        )
        found.append((first.value, node))
    return found


def test_every_firmware_event_is_in_the_board_wire_contract():
    emitted = {event for event, _node in emitted_events()}
    expected = contract_events()
    assert emitted == expected, (
        f"固件事件集与 contracts/board-wire.json 不一致："
        f"固件多出 {sorted(emitted - expected)}，缺少 {sorted(expected - emitted)}"
    )
    assert all(event.startswith("board.") for event in emitted)


def test_hello_advertises_the_same_event_set():
    text = FIRMWARE.read_text(encoding="utf-8")
    assert '"events": list(BOARD_EVENTS)' in text
    assert "BOARD_EVENTS = [" in text


def test_every_motion_fact_emission_uses_fact_fields():
    missing = [
        (event, ast.unparse(node))
        for event, node in emitted_events()
        if event in _MOTION_FACT_EVENTS and "fact_fields(" not in ast.unparse(node)
    ]
    assert missing == [], f"动作事实没带发起它的命令 id：{missing}"


def test_motion_start_records_the_request_id():
    text = FIRMWARE.read_text(encoding="utf-8")
    assert "def start(self, left, right, rate, req_id=None)" in text
    assert "motion.start(left, right, rate, mid)" in text


def test_fact_fields_uses_command_id_and_omits_it_instead_of_writing_null():
    text = FIRMWARE.read_text(encoding="utf-8")
    body = text.split("def fact_fields", 1)[1].split("\ndef ", 1)[0]
    assert 'kw["command_id"] = rid' in body
    assert "if rid is not None" in body
    assert '"id"' not in body
