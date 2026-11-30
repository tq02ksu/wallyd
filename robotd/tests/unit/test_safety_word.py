"""GH-88：Safety Word 的 robotd 本地判定与单次停止纪律。"""

from __future__ import annotations

from typing import Callable

import pytest

from robotd.input.safety_word import (
    DEFAULT_SAFETY_WORD_CONFIRM_MS,
    SafetyWordMonitor,
    classify_safety_word,
)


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

    def run_next(self) -> None:
        assert self.pending, "没有待确认的 Safety Word"
        _delay, fn = self.pending.pop(0)
        fn()

    def clear(self) -> None:
        self.pending.clear()


class Stops:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, **kwargs) -> None:
        self.calls.append(kwargs)


@pytest.mark.parametrize(
    "text",
    ["停", "停止", "停下来", "停一下", "快停", "立即停止", "紧急停止", "  停止。  ", "停下来吧"],
)
def test_safety_word_lexicon_is_fixed_and_narrow(text):
    assert classify_safety_word(text).matched is True


@pytest.mark.parametrize(
    "text",
    [
        "不要停",
        "别停",
        "先别停",
        "不要停下来",
        "停止吗",
        "能不能停",
        "可以停吗",
        "继续停止",
        "停止跟随",
        "停车",
        "阻止",
        "待会儿再停吧",
    ],
)
def test_safety_word_rejects_negation_questions_and_prefix_pollution(text):
    assert classify_safety_word(text).matched is False


def test_partial_safety_word_waits_for_short_confirmation_and_stops_without_final():
    schedule = ManualScheduler()
    stop = Stops()
    monitor = SafetyWordMonitor(request_stop=stop, schedule=schedule)

    monitor.observe_partial("utt-1", 1, "停")

    assert stop.calls == []
    assert schedule.pending and schedule.pending[0][0] == DEFAULT_SAFETY_WORD_CONFIRM_MS
    schedule.run_next()
    assert len(stop.calls) == 1
    assert stop.calls[0]["cause"].value == "user_voice"


def test_asr_revision_to_negation_cancels_pending_stop():
    schedule = ManualScheduler()
    stop = Stops()
    monitor = SafetyWordMonitor(request_stop=stop, schedule=schedule)

    monitor.observe_partial("utt-2", 1, "停")
    monitor.observe_partial("utt-2", 2, "不要停")
    monitor.observe_final("utt-2", "不要停")

    assert stop.calls == []
    assert schedule.pending == []


def test_matching_final_stops_immediately_without_waiting_for_confirmation():
    schedule = ManualScheduler()
    stop = Stops()
    monitor = SafetyWordMonitor(request_stop=stop, schedule=schedule)

    monitor.observe_final("utt-3", "停")

    assert len(stop.calls) == 1
    assert schedule.pending == []


def test_same_utterance_triggers_only_once_even_if_partial_and_final_repeat():
    schedule = ManualScheduler()
    stop = Stops()
    monitor = SafetyWordMonitor(request_stop=stop, schedule=schedule)

    assert monitor.observe_partial("utt-4", 1, "停") is True
    assert monitor.observe_partial("utt-4", 2, "停") is False
    schedule.run_next()
    assert monitor.observe_final("utt-4", "停") is True

    assert len(stop.calls) == 1


def test_distinct_utterances_reuse_the_same_stop_callable_and_are_idempotent_at_task_layer():
    schedule = ManualScheduler()
    stop = Stops()
    monitor = SafetyWordMonitor(request_stop=stop, schedule=schedule)

    monitor.observe_final("utt-5", "停")
    monitor.observe_final("utt-6", "停止")

    assert len(stop.calls) == 2
    assert all(call["cause"].value == "user_voice" for call in stop.calls)
