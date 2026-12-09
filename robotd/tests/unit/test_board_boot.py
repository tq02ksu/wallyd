"""板复位 ``boot`` 的生产者与标定缓存（GH-107，L2 离线）。

缺陷形状（修复前）：固件启动/复位推 ``boot``（板侧私有事实名，载荷含
``steps_per_m`` / ``wheelbase_mm`` / ``calib_source``）。host 把它交给
``StopCoordinator.handle_board_event``，而未登记事件在那里按 ``device=esp32``
遥测记 debug 后丢弃。USB-CDC 下复位不会重新枚举串口、也不会重跑 ``hello``，于是：

- ``pose.valid`` 一直为 true，里程不归零；
- ``steps_per_m`` 仍是复位前 ``hello`` 的旧值，换算错误且没有提示。

本文件守四条：

1. ``boot`` 由 host 模块构造**已登记**的 ``device.reset``：pose 失效、里程归零；
2. 标定缓存随 ``boot`` 刷新，换算用新值（不是旧值、不是翻倍值）；
3. ``boot`` 载荷缺失/非法时清空缓存并留 warning，位姿仍失效，后续运动明确拒绝；
4. 不新增登记事件、不把 ``boot`` 原名塞进公开事件流，仿真板也只推板侧事实。
"""

from __future__ import annotations

import logging

import pytest

from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.core.event_registry import load_event_registry
from robotd.core.types import Pose
from robotd.device.sim import SimBoard
from tests.helpers import FakeBoard, FakeClock


def make_serial_app(board: FakeBoard) -> App:
    """真机装配路径：板侧事件经 ``App._board_event`` 进 host。"""
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    app.attach_serial_board(board=board)
    app.start()
    return app


def seed_pose(app: App) -> None:
    app.state._apply_pose(Pose(x=1.2))
    app.state._apply_odometry(left_commanded=500, right_commanded=500)


def reset_events(app: App) -> list:
    return [event for event in app.kernel.recent_events(200) if event.type == "device.reset"]


def test_boot_publishes_registered_device_reset_and_refreshes_calibration():
    board = FakeBoard(steps_per_m=3200.0)
    app = make_serial_app(board)
    seed_pose(app)
    before = len(app.kernel.recent_events(200))

    board.push(
        "boot",
        {
            "fw": "poc-2.9",
            "drive_motors": True,
            "steps_per_m": 1600.0,
            "wheelbase_mm": 120.0,
            "calib_source": "board",
        },
    )

    events = app.kernel.recent_events(200)[before:]
    resets = [event for event in events if event.type == "device.reset"]
    assert len(resets) == 1, f"boot 必须产生一条已登记的 device.reset：{[e.type for e in events]}"
    reset = resets[0]
    assert reset.payload["device"] == "esp32"
    assert reset.payload["firmware"] == "poc-2.9"
    assert reset.payload["pose_valid"] is False
    assert reset.payload["odometry_reset"] is True

    snap = app.snapshot()
    assert snap["pose"]["valid"] is False, "板复位后位姿必须作废"
    assert snap["odometry"]["left_commanded"] == 0
    assert snap["odometry"]["right_commanded"] == 0

    assert app.steps_per_m == 1600.0
    assert app.board_calibration == {
        "steps_per_m": 1600.0,
        "wheelbase_mm": 120.0,
        "calib_source": "board",
    }

    # 反向/翻倍判据：1 m 必须用复位后的 1600 步/m，旧值 3200 或翻倍 3200 都算错。
    app.tasks.submit_move_distance(1.0)
    move = [args for op, args in board.calls if op == "move"][-1]
    assert move["left"] == 1600, f"复位后换算必须用新 steps_per_m，实际 {move}"
    assert move["right"] == 1600


def test_boot_does_not_publish_board_private_name_or_fake_success():
    board = FakeBoard(steps_per_m=3200.0)
    app = make_serial_app(board)
    before = len(app.kernel.recent_events(200))

    board.push("boot", {"fw": "poc-2.9", "steps_per_m": 3200.0})

    published = [event.type for event in app.kernel.recent_events(200)[before:]]
    assert "boot" not in published, "板侧私有事实名不得原样进入公开事件流"
    assert "motion.done" not in published
    assert "task.completed" not in published
    assert not load_event_registry().allows("boot"), "不得新增 boot 登记事件"


def test_boot_while_move_is_in_flight_is_not_recorded_as_completion():
    """板复位不是动作完成：在跑的任务不得被 boot 记成 completed/failed 的假成功。"""
    board = FakeBoard(steps_per_m=3200.0)
    app = make_serial_app(board)
    task = app.tasks.submit_move_distance(0.3)
    before = len(app.kernel.recent_events(200))

    board.push("boot", {"fw": "poc-2.9", "steps_per_m": 3200.0})

    published = [event.type for event in app.kernel.recent_events(200)[before:]]
    assert "motion.done" not in published
    assert "task.completed" not in published
    assert "task.failed" not in published
    assert app.tasks.get(task.task_id).state.value != "completed"


@pytest.mark.parametrize(
    "payload",
    [
        {"fw": "poc-2.9", "calib_source": "board"},  # 缺 steps_per_m
        {"fw": "poc-2.9", "steps_per_m": "not-a-number"},
        {"fw": "poc-2.9", "steps_per_m": 0},
        {"fw": "poc-2.9", "steps_per_m": -8000.0},
        {"fw": "poc-2.9", "steps_per_m": float("nan")},
        {"fw": "poc-2.9", "steps_per_m": 3200.0, "wheelbase_mm": -1},
    ],
)
def test_boot_with_missing_or_invalid_calibration_keeps_pose_invalid_and_drops_cache(payload, caplog):
    board = FakeBoard(steps_per_m=3200.0)
    app = make_serial_app(board)
    seed_pose(app)

    with caplog.at_level(logging.WARNING, logger="robotd.app"):
        board.push("boot", payload)

    snap = app.snapshot()
    assert snap["pose"]["valid"] is False, "载荷坏也必须让位姿失效，不能保留旧位姿"
    assert snap["odometry"]["left_commanded"] == 0
    assert reset_events(app), "标定坏不能吞掉复位事实"

    assert app.steps_per_m is None, "不得静默沿用复位前的旧 steps_per_m"
    assert app.board_calibration is None

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and "boot" in record.getMessage()
    ]
    assert any("steps_per_m" in message for message in warnings), warnings

    with pytest.raises(RobotdError) as ei:
        app.tasks.submit_move_distance(1.0)
    assert ei.value.code is ErrorCode.UNAVAILABLE


def test_sim_board_reset_pushes_private_boot_fact_not_public_event():
    board = SimBoard()
    seen: list[tuple[str, dict]] = []
    board._on_event = lambda event_type, payload: seen.append((event_type, payload))

    board.sim_reset()

    assert [event_type for event_type, _ in seen] == ["boot"]
    payload = seen[0][1]
    assert payload["steps_per_m"] == 8000.0
    assert payload["wheelbase_mm"] == 120.0
    assert payload["calib_source"] == "default"


def test_sim_board_boot_reaches_host_and_invalidates_pose():
    board = SimBoard()
    app = App(Config(sim=True, serial_port=""), clock=FakeClock())
    app.attach_sim_board(board)
    app.start()
    seed_pose(app)

    board.sim_reset()

    assert app.snapshot()["pose"]["valid"] is False
    assert app.snapshot()["odometry"]["left_commanded"] == 0
    assert reset_events(app)
    assert app.steps_per_m == 8000.0
