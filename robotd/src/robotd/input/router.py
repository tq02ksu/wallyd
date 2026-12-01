"""robotd 本地语音路由（GH-88）。

只有两类最终文本留在本地：

1. Safety Word（由 :mod:`robotd.input.safety_word` 在 ASR partial 与桥内并行
   ``safety_word`` 事实上判定，不以 ``speech.final`` 为前置）；
2. ``方向词 + 数字 + 单位`` 的简单移动指令。

其余文本才形成 :class:`CognitiveRequest`，交给 agentd。本模块不读模型、不读网络、
不猜默认速度，也不做开放世界语义理解。
"""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ..core.audio_runtime import INTERRUPTED_STOP_REASONS
from ..core.errors import ErrorCode, RobotdError
from ..task.executive import TaskExecutive
from .safety_word import DEFAULT_SAFETY_WORD_CONFIRM_MS, SafetyWordMonitor

log = logging.getLogger("robotd.input.router")

_TRAILING = re.compile(r"[。．.！!？?，,、\s]+$")

#: 设计文档 D4 授权的方向词。不扩同义词：``向前``、``向前移动``、``往后移动``
#: 等未列出的表达一律留在 CognitiveRequest 一侧，避免本地动作面悄悄变宽。
_MOVE_COMMAND = re.compile(
    r"^(?:请|帮我|请帮我)?"
    r"(?P<direction>前进|向前走|往前走|后退|向后退|往后退|退后)"
    r"(?P<distance>\d+(?:\.\d+)?)(?P<unit>厘米|cm|米|m)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MoveCommand:
    distance_m: float
    speed_mps: float | None = None
    source_text: str = ""
    rule: str = "move_distance@1"


@dataclass(frozen=True)
class CognitiveRequest:
    request_id: str
    utterance_id: str
    text: str
    context: Mapping[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "utterance_id": self.utterance_id,
            "text": self.text,
            "context": dict(self.context),
        }


def normalize_route_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    value = _TRAILING.sub("", value)
    return re.sub(r"\s+", "", value)


def parse_move_command(text: str) -> MoveCommand | None:
    """解析窄词表移动指令；任何缺距离/否定/疑问/复合表达都不命中。"""
    value = normalize_route_text(text)
    if not value:
        return None
    if re.search(r"(?:不要|不用|别|甭|无需|不必|勿|吗|嘛|能不能|可不可以|能否)", value):
        return None
    match = _MOVE_COMMAND.fullmatch(value)
    if match is None:
        return None
    raw = float(match.group("distance"))
    if raw <= 0:
        return None
    unit = match.group("unit").lower()
    metres = raw / 100.0 if unit in {"厘米", "cm"} else raw
    direction = match.group("direction")
    backwards = direction in {"后退", "向后退", "往后退", "退后"}
    return MoveCommand(
        distance_m=-metres if backwards else metres,
        speed_mps=None,
        source_text=value,
    )


class VoiceInputRouter:
    """把 AudioRuntime 的语音事实接到本地停止/任务或 CognitiveRequest。"""

    def __init__(
        self,
        *,
        tasks: TaskExecutive,
        request_stop: Callable[..., Any],
        emit: Callable[[str, dict[str, Any]], None],
        schedule: Callable[[int, Callable[[], None]], Any] | None = None,
        safety_word_confirm_ms: int = DEFAULT_SAFETY_WORD_CONFIRM_MS,
    ) -> None:
        self._tasks = tasks
        self._emit = emit
        self.safety_monitor = SafetyWordMonitor(
            request_stop=request_stop,
            schedule=schedule,
            confirm_ms=safety_word_confirm_ms,
        )

    # ------------------------------------------------------------ AudioRuntime 端口
    def utterance_partial(self, utterance_id: str, revision: int, text: str) -> None:
        self.safety_monitor.observe_partial(utterance_id, revision, text)

    def utterance_final(
        self,
        utterance_id: str,
        text: str,
        stop_reason: str | None,
        no_speech: bool,
    ) -> None:
        interrupted = stop_reason in INTERRUPTED_STOP_REASONS
        clean = str(text or "").strip()
        if not clean:
            # 空 final / no_speech 不产生动作，但必须撤销同一轮 partial 的待确认命中。
            self.safety_monitor.observe_final(utterance_id, "")
            return
        if self.safety_monitor.observe_final(utterance_id, clean):
            return
        if no_speech or interrupted:
            # 被中断 / 静音收尾的一轮只保留上一步的安全监视与上游审计事实；
            # 带文本的 barge_in/cancelled final 不得再被解释成新的动作或 run。
            return
        command = parse_move_command(clean)
        if command is not None:
            self._submit_local_move(utterance_id, command)
            return
        self._emit_cognitive(utterance_id, clean, stop_reason)

    def safety_word(self, utterance_id: str, text: str, revision: int | None = None) -> None:
        del revision
        self.safety_monitor.observe_word(utterance_id, text)

    # ------------------------------------------------------------ 本地动作
    def _submit_local_move(self, utterance_id: str, command: MoveCommand) -> None:
        try:
            self._tasks.submit_move_distance(command.distance_m, command.speed_mps)
        except RobotdError as exc:
            if exc.code is ErrorCode.BUSY:
                self._emit(
                    "speech.ignored",
                    {"utterance_id": utterance_id, "reason": "busy"},
                )
                return
            # 清楚但不合法的本地指令不得降级成 CognitiveRequest，否则模型可能把它
            # 重新解释成另一个动作。错误由调用方/能力层如实报告。
            log.warning("本地移动指令被拒绝：%s", exc)

    def _emit_cognitive(self, utterance_id: str, text: str, stop_reason: str | None) -> None:
        context: dict[str, Any] = {"source": "voice"}
        if stop_reason:
            context["stop_reason"] = stop_reason
        request = CognitiveRequest(
            request_id=f"cog-{uuid.uuid4().hex[:12]}",
            utterance_id=utterance_id,
            text=text,
            context=context,
        )
        self._emit("cognitive.request", request.to_payload())
