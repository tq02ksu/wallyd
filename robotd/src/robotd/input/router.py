"""robotd 本地语音路由（GH-88）。

只有两类最终文本留在本地：

1. Safety Word（由 :mod:`robotd.input.safety_word` 在 ASR partial 与桥内并行
   ``safety_word`` 事实上判定，不以 ``speech.final`` 为前置）；
2. ``方向词 + 数字 + 单位`` 的最小底盘指令（移动距离 / 旋转角度）。

其余文本才形成 :class:`CognitiveRequest`，交给 agentd。本模块不读模型、不读网络、
不猜默认速度，也不做开放世界语义理解。
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Iterable, Mapping

from ..core.audio_runtime import INTERRUPTED_STOP_REASONS
from ..core.errors import ErrorCode, RobotdError
from ..task.executive import TaskExecutive
from .safety_word import DEFAULT_SAFETY_WORD_CONFIRM_MS, SafetyWordMonitor

log = logging.getLogger("robotd.input.router")

_TRAILING = re.compile(r"[。．.！!？?，,、\s]+$")

#: 否定/疑问守卫对所有动作共用：只要句子带这些成分，就没有可判定的本地动作。
_NEGATION_OR_QUESTION = re.compile(r"(?:不要|不用|别|甭|无需|不必|勿|吗|嘛|能不能|可不可以|能否)")

#: 设计文档 D4（GH-88）授权的移动方向词。不扩同义词：``向前``、``向前移动``、
#: ``往后移动`` 等未列出的表达一律留在 CognitiveRequest 一侧。
_MOVE_DIRECTIONS = {
    "前进": 1.0,
    "向前走": 1.0,
    "往前走": 1.0,
    "后退": -1.0,
    "向后退": -1.0,
    "往后退": -1.0,
    "退后": -1.0,
}
_MOVE_UNITS = {"厘米": 0.01, "cm": 0.01, "米": 1.0, "m": 1.0}

#: GH-114 授权的最小转向词表。正号 = 左转（theta 逆时针为正），负号 = 右转。
_ROTATE_DIRECTIONS = {"向左转": 1.0, "左转": 1.0, "向右转": -1.0, "右转": -1.0}
_ROTATE_UNITS = {"度": math.pi / 180.0, "°": math.pi / 180.0}


@dataclass(frozen=True)
class MoveCommand:
    distance_m: float
    speed_mps: float | None = None
    source_text: str = ""
    rule: str = "move_distance@1"
    action: ClassVar[str] = "move_distance"

    def submit(self, tasks: TaskExecutive) -> Any:
        return tasks.submit_move_distance(self.distance_m, self.speed_mps)


@dataclass(frozen=True)
class RotateCommand:
    """原地旋转的 typed 意图：``angle_rad`` 有符号（正=左转），``direction`` 显式。"""

    angle_rad: float
    direction: str
    source_text: str = ""
    rule: str = "rotate@1"
    action: ClassVar[str] = "rotate"

    def submit(self, tasks: TaskExecutive) -> Any:
        return tasks.submit_rotate(self.angle_rad)


LocalCommand = MoveCommand | RotateCommand


@dataclass(frozen=True)
class _ActionSpec:
    """一条动作语法：方向词→符号，单位→SI 换算，以及 typed command 的构造器。

    新增动作只扩展这张表；路由不再为每个动作各写一个正则分支，也不按动作名写
    ``if/elif``。``build`` 收到的是已乘上方向符号的 SI 值。
    """

    directions: Mapping[str, float]
    units: Mapping[str, float]
    build: Callable[[float, str], LocalCommand]


def _build_move(value: float, source_text: str) -> MoveCommand:
    return MoveCommand(distance_m=value, speed_mps=None, source_text=source_text)


def _build_rotate(value: float, source_text: str) -> RotateCommand:
    return RotateCommand(
        angle_rad=value,
        direction="left" if value > 0 else "right",
        source_text=source_text,
    )


_ACTION_SPECS: tuple[_ActionSpec, ...] = (
    _ActionSpec(directions=_MOVE_DIRECTIONS, units=_MOVE_UNITS, build=_build_move),
    _ActionSpec(directions=_ROTATE_DIRECTIONS, units=_ROTATE_UNITS, build=_build_rotate),
)


def _alternation(words: Iterable[str]) -> str:
    # 长词优先：``向左转`` 必须先于 ``左转``、``cm`` 先于 ``m`` 参与匹配。
    # 同长度按字典序固定，保证同一份词表生成同一个正则（不依赖 set 迭代顺序）。
    ordered = sorted(set(words), key=lambda word: (-len(word), word))
    return "|".join(re.escape(word) for word in ordered)


_ALL_DIRECTIONS = [word for spec in _ACTION_SPECS for word in spec.directions]
_ALL_UNITS = [unit for spec in _ACTION_SPECS for unit in spec.units]
_LOCAL_COMMAND = re.compile(
    r"^(?:请|帮我|请帮我)?"
    rf"(?P<direction>{_alternation(_ALL_DIRECTIONS)})"
    r"(?P<value>\d+(?:\.\d+)?)"
    rf"(?P<unit>{_alternation(_ALL_UNITS)})$",
    re.IGNORECASE,
)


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


def parse_local_command(text: str) -> LocalCommand | None:
    """解析窄词表底盘指令；缺参数/否定/疑问/复合表达都不命中。

    命中一个方向词后只尝试该动作的规格，所以 ``前进30度``、``左转90厘米`` 这类
    方向与单位不匹配的句子不会被猜成某个动作。
    """
    value = normalize_route_text(text)
    if not value:
        return None
    if _NEGATION_OR_QUESTION.search(value):
        return None
    match = _LOCAL_COMMAND.fullmatch(value)
    if match is None:
        return None
    direction = match.group("direction")
    unit_token = match.group("unit")
    raw = float(match.group("value"))
    for spec in _ACTION_SPECS:
        sign = spec.directions.get(direction)
        if sign is None:
            continue
        unit = unit_token if unit_token in spec.units else unit_token.lower()
        scale = spec.units.get(unit)
        if scale is None:
            continue
        # 0 仍然是「清楚但非法」：保留 typed command，让 Runtime Guard 显式拒绝，
        # 而不是在语法层静默降级成 CognitiveRequest（后者可能被模型重新解释）。
        return spec.build(sign * raw * scale, value)
    return None


def parse_move_command(text: str) -> MoveCommand | None:
    """只返回移动命令；旋转语句不会冒充距离动作。"""
    parsed = parse_local_command(text)
    return parsed if isinstance(parsed, MoveCommand) else None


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
        command = parse_local_command(clean)
        if command is not None:
            self._submit_local(utterance_id, command)
            return
        self._emit_cognitive(utterance_id, clean, stop_reason)

    def safety_word(self, utterance_id: str, text: str, revision: int | None = None) -> None:
        del revision
        self.safety_monitor.observe_word(utterance_id, text)

    # ------------------------------------------------------------ 本地动作
    def _submit_local(self, utterance_id: str, command: LocalCommand) -> None:
        """typed command 自己知道如何受理；路由不按动作名写分支。"""
        try:
            command.submit(self._tasks)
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
