"""Safety Word 的 robotd 本地判定（GH-88）。

判定只依赖桥在**同一条处理后音频链**上产生的 ASR partial，或桥内独立
``SafetyWordEar`` 旁路上报的 ``safety_word`` 事实。它不等待 ``speech.final``，
也不经过 agentd、Codex、普通任务队列或审批。

partial 可能被 ASR 的后续 revision 修正（例如先出「停」再修正为「不要停」）。
因此 partial 命中先进入一个短确认窗口；final 或桥内 word 事件命中则立即停止。
同一 utterance 最多触发一次，避免重复 partial 产生第二条停止路径。
"""

from __future__ import annotations

import logging
import threading
import unicodedata
import re
from dataclasses import dataclass
from typing import Any, Callable

from ..safety.causes import StopCause

log = logging.getLogger("robotd.input.safety_word")

#: partial 命中后等待 ASR 修订的短窗口（毫秒）。final 命中不受此延迟。
DEFAULT_SAFETY_WORD_CONFIRM_MS = 150

#: 固定词表。只接受整句命中；不做同义词、中文数字或开放世界语义扩展。
SAFETY_WORDS: frozenset[str] = frozenset({"停", "停下来", "停一下", "停止", "快停", "立即停止", "紧急停止"})

NEGATION = re.compile(r"(?:不要|不用|别|甭|无需|不必|勿)")
QUESTION = re.compile(r"(?:能不能|可不可以|可以吗|是不是|要不要|能否|吗|嘛)")
_TRAILING_PUNCT = re.compile(r"[。．.！!？?，,、\s]+$")
#: 设计文档只授权 ``吧/啊/呀`` 三个句末语气词。``哦/哈`` 等未被授权的尾巴会让
#: 「停哦」「停哈」这类本不属于词表的表达命中，本轮按窄词表收窄。
_TRAILING_PARTICLES = re.compile(r"(?:吧|啊|呀)$")


@dataclass(frozen=True)
class SafetyWordMatch:
    matched: bool
    phrase: str | None = None
    reason: str = "no_match"


def normalize_safety_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    value = _TRAILING_PUNCT.sub("", value)
    value = _TRAILING_PARTICLES.sub("", value).strip()
    return value


def classify_safety_word(text: str) -> SafetyWordMatch:
    """固定词表 + 否定/疑问守卫。返回原因而不是单一布尔，便于测试与诊断。"""
    value = normalize_safety_text(text)
    if not value:
        return SafetyWordMatch(False, reason="empty")
    if NEGATION.search(value):
        return SafetyWordMatch(False, reason="negation")
    if QUESTION.search(value):
        return SafetyWordMatch(False, reason="question")
    if value not in SAFETY_WORDS:
        return SafetyWordMatch(False, reason="not_in_lexicon")
    return SafetyWordMatch(True, phrase=value, reason="matched")


def _timer_schedule(delay_ms: int, fn: Callable[[], None]) -> threading.Timer:
    timer = threading.Timer(max(0, int(delay_ms)) / 1000.0, fn)
    timer.daemon = True
    timer.start()
    return timer


class SafetyWordMonitor:
    """消费 partial/final/word 事件并调用唯一的 ``request_stop`` 回调。"""

    def __init__(
        self,
        *,
        request_stop: Callable[..., Any],
        schedule: Callable[[int, Callable[[], None]], Any] | None = None,
        confirm_ms: int = DEFAULT_SAFETY_WORD_CONFIRM_MS,
    ) -> None:
        self._request_stop = request_stop
        self._schedule = schedule or _timer_schedule
        self.confirm_ms = max(0, int(confirm_ms))
        self._lock = threading.RLock()
        self._pending: dict[str, tuple[int, Any, str]] = {}
        self._fired: set[str] = set()
        self._token = 0

    def observe_partial(self, utterance_id: str, revision: int, text: str) -> bool:
        """观察一个 partial；仅安排带短确认窗口的停止，不把 final 当前置条件。"""
        del revision  # revision 是桥的事实，不是本判定的输入
        decision = classify_safety_word(text)
        if not decision.matched:
            self._cancel(utterance_id)
            return False
        with self._lock:
            if utterance_id in self._fired or utterance_id in self._pending:
                return False
            self._token += 1
            token = self._token
            handle: Any = None
            phrase = decision.phrase or ""

            def confirm() -> None:
                self._confirm(utterance_id, token, phrase)

            self._pending[utterance_id] = (token, handle, phrase)
            handle = self._schedule(self.confirm_ms, confirm)
            # 调度器可能同步执行（测试替身）并已清掉 pending；只在仍存在时回填句柄。
            entry = self._pending.get(utterance_id)
            if entry is not None and entry[0] == token:
                self._pending[utterance_id] = (token, handle, phrase)
        return True

    def observe_final(self, utterance_id: str, text: str) -> bool:
        self._cancel(utterance_id)
        decision = classify_safety_word(text)
        if not decision.matched:
            return False
        return self._fire(utterance_id, decision.phrase or "")

    def observe_word(self, utterance_id: str, text: str) -> bool:
        """桥内 ``safety_word`` 事实：桥已做词命中，这里仍复用同一词表守卫。"""
        self._cancel(utterance_id)
        decision = classify_safety_word(text)
        if not decision.matched:
            return False
        return self._fire(utterance_id, decision.phrase or "")

    def _confirm(self, utterance_id: str, token: int, phrase: str) -> None:
        with self._lock:
            entry = self._pending.get(utterance_id)
            if entry is None or entry[0] != token:
                return
            self._pending.pop(utterance_id, None)
        self._fire(utterance_id, phrase)

    def _cancel(self, utterance_id: str) -> None:
        with self._lock:
            entry = self._pending.pop(utterance_id, None)
        if entry is None:
            return
        handle = entry[1]
        cancel = getattr(handle, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:  # noqa: BLE001 - 取消旧定时器失败不应制造第二条停路
                log.debug("取消 Safety Word 确认定时器失败", exc_info=True)

    def _fire(self, utterance_id: str, phrase: str) -> bool:
        with self._lock:
            if utterance_id in self._fired:
                # 已经由同一轮 partial/word 触发过：对调用方仍表示「这轮是 Safety Word，
                # 停止路径已处理」，但绝不产生第二次 request_stop。
                return True
            self._fired.add(utterance_id)
            if len(self._fired) > 512:
                # 有界内存；utterance_id 在实际链路里唯一，淘汰不改变当前轮判定。
                self._fired = set(list(self._fired)[-256:])
        self._request_stop(
            cause=StopCause.USER_VOICE,
            detail=f"Safety Word：{phrase}",
            source="host",
        )
        return True
