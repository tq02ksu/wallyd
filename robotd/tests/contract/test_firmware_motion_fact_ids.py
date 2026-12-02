"""GH-98：固件必须把发起动作的命令 id 带进动作事实（源码形状门禁）。

为什么是「源码形状」而不是行为测试：``firmware/robot_server_v2.py`` 是 MicroPython
入口脚本，模块级就配置引脚并进入主循环，CPython 里既 import 不了也跑不起来。它能
被验证的地方只有两处：

1. 这里——钉住**每一条**动作事实的发送点都把 ``fact_fields()`` 用上了，防止以后
   新增一个 ``event("motion.xxx", ...)`` 又漏掉 id（这正是 GH-98 的漂移方式）；
2. 真板（L4）——烧录后用 ``upload_v2.py`` + 串口看 ``motion.done`` 是否带 id。

第 1 条只是**必要条件**：它证明源码里有 id，不证明烧到板上的固件有。所以本文件
不声称「固件已更新到板子」，那条只能是 L4 证据。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIRMWARE = ROOT / "firmware" / "robot_server_v2.py"

#: 属于「某个具体动作回合」的事实：必须能说出它是谁的。
_MOTION_FACT_EVENTS = ("motion.done", "motion.aborted", "motion.progress")

_EMIT = re.compile(r'event\(\s*"(?P<event>motion\.[a-z]+)"(?P<rest>[^\n]*)')


def emit_sites() -> list[tuple[str, str]]:
    text = FIRMWARE.read_text(encoding="utf-8")
    return [(m.group("event"), m.group("rest")) for m in _EMIT.finditer(text)]


def test_every_motion_fact_emission_carries_the_request_id():
    missing = [
        (event, rest)
        for event, rest in emit_sites()
        if event in _MOTION_FACT_EVENTS and "fact_fields(" not in rest
    ]
    assert missing == [], f"动作事实没带发起它的命令 id：{missing}"


def test_motion_start_records_the_request_id():
    """``motion.start`` 必须接住 ``mid``；否则事实端口径对，源头没值。"""
    text = FIRMWARE.read_text(encoding="utf-8")
    assert "def start(self, left, right, rate, req_id=None)" in text
    assert "motion.start(left, right, rate, mid)" in text


def test_fact_fields_omits_the_key_instead_of_writing_null():
    """没有 id 时必须**省略**字段：``"id": null`` 会被 host 当成「声明了空 id」。"""
    text = FIRMWARE.read_text(encoding="utf-8")
    body = text.split("def fact_fields", 1)[1].split("\ndef ", 1)[0]
    assert 'kw["id"] = rid' in body
    assert "if rid is not None" in body
