"""GH-88：本地移动指令只接管可判定的窄表达。"""

from __future__ import annotations

import pytest

from robotd.input.router import MoveCommand, parse_move_command


@pytest.mark.parametrize(
    "text,distance_m",
    [
        ("前进30厘米", 0.3),
        ("向前走30厘米", 0.3),
        ("往前走0.3米", 0.3),
        ("向前走 30 厘米", 0.3),
        ("后退20厘米", -0.2),
        ("向后退0.2米", -0.2),
        ("往后退0.2m", -0.2),
        ("退后30cm", -0.3),
        ("请前进30厘米", 0.3),
        ("帮我前进30厘米", 0.3),
        ("请帮我前进30厘米", 0.3),
    ],
)
def test_move_command_parses_only_direction_number_unit(text, distance_m):
    parsed = parse_move_command(text)
    if distance_m is None:
        assert parsed is None
    else:
        assert isinstance(parsed, MoveCommand)
        assert parsed.distance_m == pytest.approx(distance_m)


@pytest.mark.parametrize(
    "text",
    [
        "前进",
        "往前走一点",
        "不要前进30厘米",
        "前进30厘米吗",
        "把桌上的杯子拿过来",
        "跟着我走",
        "转弯",
        "30厘米",
        "请前进三十厘米",
        # 设计 D4 只授权窄方向词；同义扩展不能悄悄进入本地动作面。
        "向前30厘米",
        "向前移动1米",
        "向后走1米",
        "往后移动0.5米",
        "往后0.2米",
    ],
)
def test_ambiguous_or_complex_sentences_stay_out_of_local_route(text):
    assert parse_move_command(text) is None
