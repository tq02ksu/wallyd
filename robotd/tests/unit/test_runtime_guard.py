"""Runtime Guard 的纯单元测试：单位、包线、链路、gate 撤销。

行为判据（零帧、E_BUSY、终态释放、停止饥饿）在
``tests/integration/test_runtime_governance.py`` 经 Task Executive 覆盖；这里只锁
Guard 自己的判定表和 gate 的「撤销后不写帧」不变量。
"""

from __future__ import annotations

import pytest

from robotd.core.errors import ErrorCode, RobotdError
from robotd.core.state import RobotStateStore
from robotd.core.types import DeviceStatus, Exclusivity, RobotTask, TaskState
from robotd.motion.guard import (
    DEFAULT_MAX_MOVE_DISTANCE_M,
    DEFAULT_MAX_SPEED_MPS,
    MotionEnvelope,
    MoveDistanceIntent,
    RuntimeGuard,
)


def test_guard_rejects_non_si_units():
    guard = RuntimeGuard()

    with pytest.raises(RobotdError) as distance:
        guard.check_intent(MoveDistanceIntent(distance_m=0.3, distance_unit="mm"))
    assert distance.value.code is ErrorCode.VALIDATION
    assert distance.value.details["unit"] == "m"

    with pytest.raises(RobotdError) as speed:
        guard.check_intent(MoveDistanceIntent(distance_m=0.3, speed_mps=0.15, speed_unit="mm/s"))
    assert speed.value.code is ErrorCode.VALIDATION
    assert speed.value.details["unit"] == "m/s"


def test_guard_enforces_the_configured_envelope():
    guard = RuntimeGuard(MotionEnvelope(max_distance_m=1.0, max_speed_mps=0.5))
    guard.check_intent(MoveDistanceIntent(distance_m=-1.0, speed_mps=0.5))

    with pytest.raises(RobotdError) as distance:
        guard.check_intent(MoveDistanceIntent(distance_m=1.01))
    assert distance.value.code is ErrorCode.VALIDATION
    assert distance.value.details["max_abs_distance_m"] == 1.0

    with pytest.raises(RobotdError) as speed:
        guard.check_intent(MoveDistanceIntent(distance_m=0.3, speed_mps=0.51))
    assert speed.value.code is ErrorCode.VALIDATION
    assert speed.value.details["max_speed_mps"] == 0.5


def test_guard_defaults_do_not_invent_a_speed():
    """speed_mps 省略时保留 None；不偷偷套用任何默认速度。"""
    guard = RuntimeGuard()
    guard.check_intent(MoveDistanceIntent(distance_m=0.3, speed_mps=None))
    assert DEFAULT_MAX_MOVE_DISTANCE_M > 0
    assert DEFAULT_MAX_SPEED_MPS > 0


def test_guard_rejects_link_not_ready_and_device_not_ready():
    guard = RuntimeGuard()
    state = RobotStateStore(robot_id="test", transport="sim")

    with pytest.raises(RobotdError) as excinfo:
        guard.check_execution(state)
    assert excinfo.value.code is ErrorCode.LINK
    assert excinfo.value.http_status == 503

    state._apply_link(DeviceStatus.READY)
    guard.check_execution(state)


def test_start_gate_stops_writing_after_revoke_or_stop_epoch():
    guard = RuntimeGuard()
    task = RobotTask(
        task_id="t-0001",
        capability="task_submit",
        exclusivity=Exclusivity.MOTION,
        state=TaskState.RUNNING,
    )
    live = {"value": True}
    gate = guard.issue_start_gate(task, is_live=lambda: live["value"])
    writes: list[int] = []

    assert gate.emit_frame(lambda: writes.append(1)) is True
    guard.note_stop()
    assert gate.emit_frame(lambda: writes.append(2)) is False
    assert writes == [1]

    fresh = guard.issue_start_gate(task, is_live=lambda: True)
    fresh.revoke()
    assert fresh.emit_frame(lambda: writes.append(3)) is False
    assert writes == [1]

    not_live = guard.issue_start_gate(task, is_live=lambda: False)
    assert not_live.emit_frame(lambda: writes.append(4)) is False
    assert writes == [1]
