"""GH-108：固件自主停机（看门狗）必须补发已登记的 ``safety.stopped``。

为什么是源码形状门禁：``firmware/robot_server_v2.py`` 是 MicroPython 入口脚本，
模块级就配置引脚并进入主循环，CPython 里既 import 不了也跑不起来。行为只能由
真机验证（L4，并入 #113）。这里钉住：

1. 看门狗分支同时发出动作终态（``motion.aborted``，带发起动作的 id）和
   ``safety.stopped{source:"board", reason:"watchdog"}``；
2. 动作终态在前、安全事实在后——``safety.stopped`` 只补安全记录，不改写动作结论；
3. 事实写完之后才按 ``RELEASE_ON_WATCHDOG`` 脱机；
4. ``safety.stopped`` 只有这一处发送点（host 发起的 stop 由 host 自己记账）。

本文件只证明源码里有这些发送点，不声称板子已经烧录（L4 证据见 #113）。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIRMWARE = ROOT / "firmware" / "robot_server_v2.py"


def watchdog_branch() -> str:
    text = FIRMWARE.read_text(encoding="utf-8")
    start = text.index("if self.hb_age() > HEARTBEAT_TIMEOUT_MS:")
    end = text.index("# 相位累加", start)
    return text[start:end]


def test_watchdog_branch_emits_the_registered_safety_stopped_event():
    branch = watchdog_branch()
    assert 'event("safety.stopped"' in branch
    assert 'reason="watchdog"' in branch
    assert 'source="board"' in branch
    assert "hb_age_ms=" in branch, "看门狗诊断值必须随安全事实一起上报"


def test_watchdog_branch_keeps_the_action_fact_before_the_safety_record():
    branch = watchdog_branch()
    aborted = branch.index('event("motion.aborted"')
    stopped = branch.index('event("safety.stopped"')
    assert aborted < stopped, "动作终态先落；safety.stopped 不得改写动作结论"
    assert "fact_fields(" in branch[aborted:stopped], "动作事实仍必须带回发起动作的 id"


def test_watchdog_branch_releases_ena_after_recording_the_facts():
    branch = watchdog_branch()
    stopped = branch.index('event("safety.stopped"')
    release = branch.index('ena_set(False, "watchdog")')
    assert stopped < release, "先记录事实，再脱机"


def test_safety_stopped_is_emitted_from_the_watchdog_path_only():
    text = FIRMWARE.read_text(encoding="utf-8")
    assert text.count('event("safety.stopped"') == 1, (
        "host 发起的 stop 不应由固件再发 safety.stopped，否则一次停止会被记两次"
    )
