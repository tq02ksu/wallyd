"""板侧 wire event 的唯一校验点。

板侧只有一组很小的设备事实。它们使用 ``board.*`` 私有命名空间，不是 robotd 的
公开事件；本模块只做 wire contract 校验，不发布事件，也不猜 RobotTask 归属。
映射发生在 ``App``/``SerialMotion``，公开事件由它们如何补全 payload 决定。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from ..interfaces.ports import BoardEvent

__all__ = [
    "BOARD_BOOT",
    "BOARD_ENA_CHANGED",
    "BOARD_ENA_RELEASE_SCHEDULED",
    "BOARD_MOTION_ABORTED",
    "BOARD_MOTION_DONE",
    "BOARD_MOTION_PROGRESS",
    "BoardProtocolError",
    "board_event_types",
    "parse_board_event",
    "require_board_event_set",
]

BOARD_BOOT = "board.boot"
BOARD_ENA_CHANGED = "board.ena.changed"
BOARD_ENA_RELEASE_SCHEDULED = "board.ena.release_scheduled"
BOARD_MOTION_PROGRESS = "board.motion.progress"
BOARD_MOTION_DONE = "board.motion.done"
BOARD_MOTION_ABORTED = "board.motion.aborted"

_DEFAULT_CONTRACT_PATH = Path(__file__).resolve().parents[4] / "contracts" / "board-wire.json"


class BoardProtocolError(ValueError):
    """板侧帧不符合 wire contract。调用方应丢弃整条事实。"""


@dataclass(frozen=True)
class _FieldRule:
    kind: str
    required: bool
    enum: tuple[Any, ...]
    minimum: float | None
    maximum: float | None


@dataclass(frozen=True)
class BoardWireContract:
    protocol: int
    events: Mapping[str, Mapping[str, _FieldRule]]


def _parse_field(name: str, raw: Any, *, event_type: str) -> _FieldRule:
    if not isinstance(raw, Mapping):
        raise BoardProtocolError(f"{event_type}.{name} 的字段声明必须是对象")
    kind = raw.get("type")
    if kind not in {"string", "integer", "number", "boolean", "object", "array"}:
        raise BoardProtocolError(f"{event_type}.{name} 的 type 不受支持：{kind!r}")
    required = raw.get("required", False)
    if not isinstance(required, bool):
        raise BoardProtocolError(f"{event_type}.{name}.required 必须是布尔值")
    enum_raw = raw.get("enum", [])
    if not isinstance(enum_raw, list):
        raise BoardProtocolError(f"{event_type}.{name}.enum 必须是数组")
    minimum = raw.get("minimum")
    maximum = raw.get("maximum")
    for label, bound in (("minimum", minimum), ("maximum", maximum)):
        if bound is not None and (
            isinstance(bound, bool) or not isinstance(bound, (int, float)) or not math.isfinite(float(bound))
        ):
            raise BoardProtocolError(f"{event_type}.{name}.{label} 必须是有限数值")
    return _FieldRule(
        kind=str(kind),
        required=required,
        enum=tuple(enum_raw),
        minimum=None if minimum is None else float(minimum),
        maximum=None if maximum is None else float(maximum),
    )


def _contract_path() -> Path:
    return Path(os.environ.get("ROBOTD_BOARD_WIRE_CONTRACT", _DEFAULT_CONTRACT_PATH))


@lru_cache(maxsize=1)
def _load_cached(path: str) -> BoardWireContract:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"读不到板侧 wire contract {path}") from exc
    if not isinstance(data, Mapping):
        raise BoardProtocolError("板侧 wire contract 根节点必须是对象")
    protocol = data.get("protocol")
    if not isinstance(protocol, int) or isinstance(protocol, bool):
        raise BoardProtocolError("板侧 wire contract 缺整数 protocol")
    raw_events = data.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        raise BoardProtocolError("板侧 wire contract 缺 events[]")

    events: dict[str, dict[str, _FieldRule]] = {}
    for raw_event in raw_events:
        if not isinstance(raw_event, Mapping):
            raise BoardProtocolError("events[] 元素必须是对象")
        event_type = raw_event.get("type")
        if not isinstance(event_type, str) or not event_type.startswith("board."):
            raise BoardProtocolError(f"板侧事件必须使用 board.* 命名空间：{event_type!r}")
        if event_type in events:
            raise BoardProtocolError(f"板侧事件重复登记：{event_type}")
        raw_fields = raw_event.get("fields")
        if not isinstance(raw_fields, Mapping):
            raise BoardProtocolError(f"{event_type}.fields 必须是对象")
        events[event_type] = {
            str(name): _parse_field(str(name), rule, event_type=event_type)
            for name, rule in raw_fields.items()
        }
    return BoardWireContract(protocol=protocol, events=events)


def load_board_wire_contract() -> BoardWireContract:
    return _load_cached(str(_contract_path()))


def board_event_types() -> frozenset[str]:
    return frozenset(load_board_wire_contract().events)


def require_board_event_set(raw: Any, *, where: str = "hello.events") -> frozenset[str]:
    """校验 hello 自报的事件集合与本机 wire contract 精确相等。"""
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise BoardProtocolError(f"{where} 必须是字符串数组")
    advertised = frozenset(raw)
    if len(advertised) != len(raw):
        raise BoardProtocolError(f"{where} 含重复事件名")
    expected = board_event_types()
    if advertised != expected:
        missing = sorted(expected - advertised)
        extra = sorted(advertised - expected)
        raise BoardProtocolError(f"{where} 与 wire contract 不一致：缺少 {missing}，多出 {extra}")
    return advertised


def _matches_type(value: Any, kind: str) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "object":
        return isinstance(value, Mapping)
    if kind == "array":
        return isinstance(value, list)
    return False


def parse_board_event(message: Mapping[str, Any]) -> BoardEvent:
    """校验并返回一条板侧事实；违反契约时抛 ``BoardProtocolError``。"""
    raw_type = message.get("ev")
    if not isinstance(raw_type, str):
        raise BoardProtocolError("板侧事件缺字符串 ev")
    fields = load_board_wire_contract().events.get(raw_type)
    if fields is None:
        raise BoardProtocolError(f"板侧事件未登记：{raw_type!r}")

    payload = {key: value for key, value in message.items() if key != "ev"}
    unknown = sorted(set(payload) - set(fields))
    if unknown:
        raise BoardProtocolError(f"{raw_type} 含未声明字段：{unknown}")
    for name, rule in fields.items():
        if name not in payload or payload[name] is None:
            if rule.required:
                raise BoardProtocolError(f"{raw_type} 缺必填字段 {name}")
            continue
        value = payload[name]
        if not _matches_type(value, rule.kind):
            raise BoardProtocolError(f"{raw_type}.{name} 必须是 {rule.kind}：{value!r}")
        if rule.enum and value not in rule.enum:
            raise BoardProtocolError(f"{raw_type}.{name}={value!r} 不在枚举 {list(rule.enum)!r}")
        if rule.minimum is not None and float(value) < rule.minimum:
            raise BoardProtocolError(f"{raw_type}.{name} 小于 {rule.minimum}")
        if rule.maximum is not None and float(value) > rule.maximum:
            raise BoardProtocolError(f"{raw_type}.{name} 大于 {rule.maximum}")
    return BoardEvent(type=raw_type, payload=payload)
