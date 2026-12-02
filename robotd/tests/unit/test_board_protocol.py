"""板侧 wire contract：命名空间、必填字段和 hello 对账。"""

from __future__ import annotations

import pytest

from robotd.device.board_protocol import (
    BoardProtocolError,
    board_event_types,
    parse_board_event,
    require_board_event_set,
)


def test_board_events_are_private_and_exactly_the_six_firmware_facts():
    assert board_event_types() == {
        "board.boot",
        "board.ena.changed",
        "board.ena.release_scheduled",
        "board.motion.progress",
        "board.motion.done",
        "board.motion.aborted",
    }


def test_valid_motion_fact_keeps_command_id_separate_from_reply_id():
    fact = parse_board_event({"ev": "board.motion.done", "command_id": 7, "steps": 2400})
    assert fact.type == "board.motion.done"
    assert fact.payload == {"command_id": 7, "steps": 2400}


def test_hello_event_set_must_match_exactly():
    events = sorted(board_event_types())
    assert require_board_event_set(events) == board_event_types()
    with pytest.raises(BoardProtocolError, match="缺少"):
        require_board_event_set(events[:-1])
    with pytest.raises(BoardProtocolError, match="多出"):
        require_board_event_set([*events, "board.debug"])


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ({"ev": "motion.done", "steps": 1}, "未登记"),
        ({"ev": "board.motion.done"}, "缺必填字段 steps"),
        ({"ev": "board.motion.done", "steps": 1, "id": 7}, "未声明字段"),
        ({"ev": "board.motion.progress", "p": 1.2}, "大于 1.0"),
        ({"ev": "board.ena.changed", "state": "unknown"}, "不在枚举"),
    ],
)
def test_invalid_board_event_is_rejected_whole(message, reason):
    with pytest.raises(BoardProtocolError, match=reason):
        parse_board_event(message)
