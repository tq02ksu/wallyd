"""GH-88/GH-114：本地底盘指令只接管可判定的窄表达。

GH-114 把动作面从「移动 + 距离」扩到「移动 + 距离 / 旋转 + 角度」。解析由一张
动作规格表驱动：动作词、方向符号与单位换算都是数据，而不是每条动作各写一个
正则分支；路由只把解析出的 typed command 交给 Task Executive。
"""

from __future__ import annotations

import math
import re

import pytest

from robotd.input.router import (
    MoveCommand,
    RotateCommand,
    parse_local_command,
    parse_move_command,
)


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


@pytest.mark.parametrize(
    "text,angle_rad,direction",
    [
        ("向左转90度", math.pi / 2, "left"),
        ("左转 90 度", math.pi / 2, "left"),
        ("向右转90度", -math.pi / 2, "right"),
        ("右转90度", -math.pi / 2, "right"),
        ("向左转45度", math.pi / 4, "left"),
        ("向右转90°", -math.pi / 2, "right"),
        ("请向左转90度", math.pi / 2, "left"),
        ("帮我向右转15.5度", -math.radians(15.5), "right"),
    ],
)
def test_rotate_command_keeps_angle_and_direction(text, angle_rad, direction):
    parsed = parse_local_command(text)
    assert isinstance(parsed, RotateCommand)
    assert parsed.action == "rotate"
    assert parsed.direction == direction
    assert parsed.angle_rad == pytest.approx(angle_rad)
    # 反向判据：方向/符号若被抹掉或翻反，上面的 angle_rad/direction 断言会变红。
    # 移动解析器不得把旋转语句当成距离动作。
    assert parse_move_command(text) is None


@pytest.mark.parametrize("text", ["向左转", "左转", "向右转", "右转", "转个弯", "转弯90度"])
def test_rotate_without_an_explicit_angle_is_not_a_local_action(text):
    """缺参不得被猜成 90° 之类的默认角度。"""
    assert parse_local_command(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "向左转九十度",  # 中文数字不解析
        "前进30度",  # 移动方向 + 旋转单位
        "左转90厘米",  # 旋转方向 + 移动单位
        "往左转90度",  # 设计未授权的方向词
        "不要左转90度",  # 否定
        "向左转90度吗",  # 疑问
        "向左转1.5圈",  # 非授权单位
    ],
)
def test_rotate_ambiguous_or_unauthorized_forms_stay_out(text):
    assert parse_local_command(text) is None


@pytest.mark.parametrize(("text", "expected"), [("往前走 30 厘米", 0.3), ("后退 20 厘米", -0.2)])
def test_move_commands_are_typed_through_the_same_grammar(text, expected):
    parsed = parse_local_command(text)
    assert isinstance(parsed, MoveCommand)
    assert parsed.distance_m == pytest.approx(expected)
    assert parse_local_command("左转90度") is not None
    assert parse_move_command("左转90度") is None


def test_zero_value_still_parses_so_the_runtime_guard_rejects_it_explicitly():
    """0 是「清楚但非法」，交给 guard 明确拒绝；不在语法层静默降级成认知请求。"""
    assert isinstance(parse_local_command("向左转0度"), RotateCommand)
    assert isinstance(parse_local_command("前进0厘米"), MoveCommand)


def test_router_keeps_one_shared_grammar_instead_of_per_action_regex_branches():
    """反向判据：若有人重新加一个 ``_ROTATE_COMMAND`` 之类的写死分支，本断言变红。"""
    from robotd.input import router

    patterns = {name for name, value in vars(router).items() if isinstance(value, re.Pattern)}
    # 共享的句末标点、否定/疑问守卫与唯一动作语法；没有任何 _ROTATE_COMMAND 之类。
    assert patterns == {"_TRAILING", "_NEGATION_OR_QUESTION", "_LOCAL_COMMAND"}
