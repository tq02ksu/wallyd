"""GH-88：Safety Word 的 robotd 本地判定与单次停止纪律。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

from robotd.input.safety_word import (
    DEFAULT_SAFETY_WORD_CONFIRM_MS,
    NEGATION,
    QUESTION,
    SAFETY_WORDS,
    SafetyWordMonitor,
    _TRAILING_PARTICLES,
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
        # 设计只授权 吧/啊/呀；哦/哈 不在词表内，不能因为尾巴被剥掉就命中。
        "停哦",
        "停哈",
        # 只放宽**一个**句末语气词，且先剥标点：多语气词/标点后再带语气词不命中。
        "停吧吧",
        "停啊吧",
        "停。吧",
    ],
)
def test_safety_word_rejects_negation_questions_and_prefix_pollution(text):
    assert classify_safety_word(text).matched is False


def test_bridge_safety_lexicon_matches_robotd_authoritative_list():
    """桥侧并行 Safety Word 消费者只做候选提前量，robotd 的词表仍是权威。

    两份固定词表一旦漂移，桥会漏报（robotd 收不到事实）或多报（把未授权表达送上
    停止路径）。这里直接读生产 Swift 源码，改名/改词都会让测试先红。
    """
    source = (Path(__file__).resolve().parents[3] / "scripts" / "mac_speech.swift").read_text(
        encoding="utf-8"
    )
    match = re.search(r"static let lexicon: \[String\] = \[(.*?)\]", source, re.S)
    assert match is not None, "Swift 桥里找不到 SafetyWordGate.lexicon"
    bridge_words = set(re.findall(r'"([^"]+)"', match.group(1)))
    assert bridge_words == set(SAFETY_WORDS)


def _swift_safety_gate_body() -> str:
    source = (Path(__file__).resolve().parents[3] / "scripts" / "mac_speech.swift").read_text(
        encoding="utf-8"
    )
    return source.split("struct SafetyWordGate {", 1)[1].split("\n}\n", 1)[0]


def _python_alternatives(pattern: re.Pattern[str]) -> set[str]:
    match = re.search(r"\(\?:([^()]*)\)", pattern.pattern)
    assert match is not None, f"找不到正则择一列表：{pattern.pattern}"
    return set(match.group(1).split("|"))


def test_bridge_safety_guards_match_robotd_normalisation():
    """桥侧词表副本的否定/疑问/语气词守卫不能比 robotd 更宽，也不能更窄。

    词表本身有上面那条防漂移测试；这里钉住同样的守卫集合与归一顺序。桥只决定
    「何时上报事实」，robotd 仍会复核，所以更宽会制造无谓的复核流量，更窄则会
    让真话停不上来。
    """
    body = _swift_safety_gate_body()

    particles = re.search(r'trailingParticle: Set<Character> = Set\("([^"]*)"\)', body)
    assert particles is not None, "Swift 桥里找不到 trailingParticle"
    assert set(particles.group(1)) == _python_alternatives(_TRAILING_PARTICLES)

    for swift_name, python_pattern in (("negation", NEGATION), ("question", QUESTION)):
        swift_list = re.search(rf"{swift_name}: \[String\] = \[(.*?)\]", body, re.S)
        assert swift_list is not None, f"Swift 桥里找不到 {swift_name}"
        assert set(re.findall(r'"([^"]+)"', swift_list.group(1))) == _python_alternatives(python_pattern)

    # 归一口径：先剥句末标点，再剥**一个**授权语气词。顺序反了会把「停。吧」
    # 归一到「停」，放宽词表。
    punct_at = body.index("trailingPunct.contains")
    particle_at = body.index("trailingParticle.contains")
    assert punct_at < particle_at
    assert body.count("trailingParticle.contains") == 1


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
