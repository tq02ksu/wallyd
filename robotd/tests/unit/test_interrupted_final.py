"""GH-88：被中断的 final 只做审计，且 robotd / agentd 对中断终态的集合必须一致。

评审 §1：``barge_in`` / ``cancelled`` / ``muted`` 等中断终态的 final 即使带文本，
也只能进入 Safety Word 监视与上游审计，**不得**生成 RobotTask 或
``cognitive.request``。robotd 的路由层和 agentd 的事件桥各有一道闸；这里把两边的
集合钉在一起，任何一侧悄悄放宽都会先红。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

from robotd.input.router import INTERRUPTED_STOP_REASONS, VoiceInputRouter

REPO_ROOT = Path(__file__).resolve().parents[3]


class ManualScheduler:
    def __init__(self) -> None:
        self.pending: list[tuple[int, Callable[[], None]]] = []

    class Handle:
        def __init__(self, scheduler: "ManualScheduler", entry: tuple[int, Callable[[], None]]) -> None:
            self._scheduler = scheduler
            self._entry = entry

        def cancel(self) -> None:
            if self._entry in self._scheduler.pending:
                self._scheduler.pending.remove(self._entry)

    def __call__(self, delay_ms: int, fn: Callable[[], None]) -> "ManualScheduler.Handle":
        entry = (delay_ms, fn)
        self.pending.append(entry)
        return self.Handle(self, entry)


class RecordingHub:
    def __init__(self) -> None:
        self.tasks: list[tuple[float, float | None]] = []
        self.stops: list[dict[str, object]] = []
        self.events: list[tuple[str, dict[str, object]]] = []

    def submit_move_distance(self, distance_m: float, speed_mps: float | None = None) -> None:
        self.tasks.append((distance_m, speed_mps))

    def request_stop(self, **kwargs: object) -> None:
        self.stops.append(dict(kwargs))

    def emit(self, name: str, payload: dict[str, object]) -> None:
        self.events.append((name, payload))


def make_router() -> tuple[VoiceInputRouter, RecordingHub, ManualScheduler]:
    hub = RecordingHub()
    schedule = ManualScheduler()
    router = VoiceInputRouter(
        tasks=hub,  # type: ignore[arg-type]
        request_stop=hub.request_stop,
        emit=hub.emit,
        schedule=schedule,
    )
    return router, hub, schedule


def test_agentd_interrupted_reasons_match_robotd_authoritative_set():
    """两道闸的集合必须逐字一致；单边扩缩会留下绕过路径。"""
    source = (REPO_ROOT / "agentd" / "src" / "agentd" / "robotd-event-bridge.ts").read_text(encoding="utf-8")
    body = source.split("function isInterrupted", 1)[1].split("}", 1)[0]
    agentd_reasons = set(re.findall(r"case '([^']+)':", body))
    assert agentd_reasons == set(INTERRUPTED_STOP_REASONS)


@pytest.mark.parametrize("stop_reason", sorted(INTERRUPTED_STOP_REASONS))
def test_interrupted_final_creates_neither_local_move_nor_cognitive_request(stop_reason):
    router, hub, schedule = make_router()
    # 同一轮先有一个待确认的「停」命中：带文本的中断 final 也必须把它撤销，
    # 不能留下一个到期后仍然停车的定时器。
    router.utterance_partial("utt-move", 1, "停")
    assert len(schedule.pending) == 1

    router.utterance_final("utt-move", "前进30厘米", stop_reason, False)
    router.utterance_final("utt-complex", "把桌上的杯子拿过来", stop_reason, False)

    assert schedule.pending == []
    assert hub.stops == []
    assert hub.tasks == []
    assert hub.events == []


@pytest.mark.parametrize("stop_reason", sorted(INTERRUPTED_STOP_REASONS))
def test_interrupted_final_still_cancels_a_pending_safety_word_hit(stop_reason):
    """中断终态不能把「已听到停」的待确认命中留在定时器上。"""
    router, hub, schedule = make_router()
    router.utterance_partial("utt-pending", 1, "停")
    assert len(schedule.pending) == 1

    router.utterance_final("utt-pending", "", stop_reason, True)

    assert schedule.pending == []
    assert hub.stops == []
    assert hub.tasks == []
    assert hub.events == []


def test_endpoint_final_is_not_interrupted_and_still_routes():
    """反向：正常说完的 final 仍然照常本地执行，闸只拦中断终态。"""
    router, hub, _schedule = make_router()

    router.utterance_final("utt-ok", "前进30厘米", "endpoint", False)

    assert hub.tasks == [(0.3, None)]
    assert hub.events == []


def test_endpoint_final_with_complex_text_emits_cognitive_request():
    router, hub, _schedule = make_router()

    router.utterance_final("utt-cog", "把桌上的杯子拿过来", "endpoint", False)

    assert hub.tasks == []
    assert [name for name, _payload in hub.events] == ["cognitive.request"]
    assert hub.events[0][1]["context"] == {"source": "voice", "stop_reason": "endpoint"}
