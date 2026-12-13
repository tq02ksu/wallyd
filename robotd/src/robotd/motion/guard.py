"""Runtime Guard 与 lock-scoped start gate（GH-87）。

Guard 是**执行边界**的判定者，不是第二份机器人状态：参数、单位、包线、链路、
设备与执行期条件都从调用方传入的权威记录读取。Arbiter 仍拥有 ``base_motion``
的归属；这里只负责「这次启动/这一帧现在允许吗」。

关键时序（GH-86 D7 遗留项）：gate 在 Task Executive 的任务锁内创建，实际
``motion.start`` 在锁外执行。``emit_frame`` 把「检查仍可运行」和「写一帧」
放在同一把 gate 锁里，``revoke`` 也走这把锁，因此停止返回后不会再有新帧；
阻塞的设备握手必须留在 ``emit_frame`` 之外，不能把撤销拖住。
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from typing import Any, Callable

from ..core.errors import ErrorCode, RobotdError
from ..core.state import RobotStateStore
from ..core.types import DeviceStatus, RobotTask

__all__ = [
    "DEFAULT_MAX_MOVE_DISTANCE_M",
    "DEFAULT_MAX_ROTATE_ANGLE_RAD",
    "DEFAULT_MAX_SPEED_MPS",
    "MotionEnvelope",
    "MotionStartGate",
    "MoveDistanceIntent",
    "RotateIntent",
    "RuntimeGuard",
]

#: M0 的软件理智上限，不是硬件能力声明。真实包线由 #89/#80 实测后替换；
#: 在拿到一手依据前不写入 ``contracts/openapi.yaml``（GH-85 D1）。
DEFAULT_MAX_MOVE_DISTANCE_M = 1.0
DEFAULT_MAX_SPEED_MPS = 0.5
#: 旋转的软件理智上限（弧度），不是硬件能力声明。±π 覆盖常见的 90°/180° 转向，
#: 同时拒绝「转一圈」这类需要先冻结物理约定才能执行的多义指令（GH-114）。
DEFAULT_MAX_ROTATE_ANGLE_RAD = math.pi

_DISTANCE_UNIT = "m"
_SPEED_UNIT = "m/s"
_ANGLE_UNIT = "rad"


@dataclass(frozen=True)
class MotionEnvelope:
    """执行包线。可由配置覆盖；只约束 robotd 允许下发的运动意图。"""

    max_distance_m: float = DEFAULT_MAX_MOVE_DISTANCE_M
    max_speed_mps: float = DEFAULT_MAX_SPEED_MPS
    max_rotate_angle_rad: float = DEFAULT_MAX_ROTATE_ANGLE_RAD


@dataclass(frozen=True)
class MoveDistanceIntent:
    """带显式单位的直线位移意图。

    单位是执行边界的一部分：只接受 SI 的 ``m`` 与 ``m/s``。HTTP 字段名已经
    编码单位，这里再做一次显式校验，避免内部调用绕过契约。
    """

    distance_m: float
    speed_mps: float | None = None
    distance_unit: str = _DISTANCE_UNIT
    speed_unit: str = _SPEED_UNIT


@dataclass(frozen=True)
class RotateIntent:
    """原地旋转意图：有符号弧度，正=左转（逆时针），负=右转（顺时针）。

    与 :class:`robotd.core.types.Pose` 的坐标系一致（theta 逆时针为正）。板侧
    ``rotate`` op 的参数是带符号步数，方向换算在 Device Adapter 内完成。
    """

    angle_rad: float
    angle_unit: str = _ANGLE_UNIT


class MotionStartGate:
    """一次运动启动的许可。

    - 在 Task Executive 的受理临界区内创建；
    - ``emit_frame`` 在锁内完成「仍未撤销 + 仍可运行 + 写一帧」；
    - ``revoke`` 与 ``emit_frame`` 互斥，所以撤销返回后不会再有新帧。

    ``write`` 必须是有界工作。慢速/阻塞的握手属于 ``start`` 的前置步骤，不能放进
    ``write``，否则会拖住撤销路径。
    """

    def __init__(self, *, task_id: str, can_run: Callable[[], bool]) -> None:
        self.task_id = task_id
        self._can_run = can_run
        self._lock = threading.Lock()
        self._revoked = False

    @property
    def revoked(self) -> bool:
        with self._lock:
            return self._revoked

    def revoke(self) -> None:
        with self._lock:
            self._revoked = True

    def emit_frame(self, write: Callable[[], None]) -> bool:
        """若仍可运行则写一帧并返回 True；否则不写并返回 False。"""
        with self._lock:
            if self._revoked:
                return False
            if not self._can_run():
                # 任务已终态/链路已断/epoch 已过：这是一次性失效，不再恢复。
                self._revoked = True
                return False
            write()
            return True


class RuntimeGuard:
    """M0 最小执行治理：参数/单位/链路/设备/安全状态检查。"""

    def __init__(self, envelope: MotionEnvelope | None = None) -> None:
        self._envelope = envelope or MotionEnvelope()
        self._epoch_lock = threading.Lock()
        self._stop_epoch = 0

    @property
    def envelope(self) -> MotionEnvelope:
        return self._envelope

    def check_intent(self, intent: MoveDistanceIntent | RotateIntent) -> None:
        """参数与单位检查；失败不触碰任何状态，也不产生运动帧。"""
        if isinstance(intent, RotateIntent):
            self._check_rotate(intent)
            return
        self._check_move(intent)

    def _check_move(self, intent: MoveDistanceIntent) -> None:
        if intent.distance_unit != _DISTANCE_UNIT:
            raise RobotdError(
                ErrorCode.VALIDATION,
                f"distance_m 的单位必须是 {_DISTANCE_UNIT}（米）",
                {"field": "distance_m", "unit": _DISTANCE_UNIT},
            )
        if intent.speed_unit != _SPEED_UNIT:
            raise RobotdError(
                ErrorCode.VALIDATION,
                f"speed_mps 的单位必须是 {_SPEED_UNIT}（米/秒）",
                {"field": "speed_mps", "unit": _SPEED_UNIT},
            )

        distance = _finite(intent.distance_m, "distance_m")
        if distance == 0.0:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "distance_m 必须不为 0（正=前进，负=后退）",
                {"field": "distance_m", "unit": _DISTANCE_UNIT, "nonzero": True},
            )
        if abs(distance) > self._envelope.max_distance_m:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "distance_m 超出执行包线",
                {
                    "field": "distance_m",
                    "unit": _DISTANCE_UNIT,
                    "max_abs_distance_m": self._envelope.max_distance_m,
                },
            )

        if intent.speed_mps is None:
            # 不发明默认速度：缺省值仍由契约标为 deferred_to_runtime_guard。
            return
        speed = _finite(intent.speed_mps, "speed_mps")
        if speed <= 0.0:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "speed_mps 必须是大于 0 的速度大小（方向由 distance_m 的符号决定）",
                {"field": "speed_mps", "unit": _SPEED_UNIT, "exclusive_minimum": 0},
            )
        if speed > self._envelope.max_speed_mps:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "speed_mps 超出执行包线",
                {
                    "field": "speed_mps",
                    "unit": _SPEED_UNIT,
                    "max_speed_mps": self._envelope.max_speed_mps,
                },
            )

    def _check_rotate(self, intent: RotateIntent) -> None:
        if intent.angle_unit != _ANGLE_UNIT:
            raise RobotdError(
                ErrorCode.VALIDATION,
                f"angle_rad 的单位必须是 {_ANGLE_UNIT}（弧度）",
                {"field": "angle_rad", "unit": _ANGLE_UNIT},
            )

        angle = _finite(intent.angle_rad, "angle_rad")
        if angle == 0.0:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "angle_rad 必须不为 0（正=左转，负=右转）",
                {"field": "angle_rad", "unit": _ANGLE_UNIT, "nonzero": True},
            )
        if abs(angle) > self._envelope.max_rotate_angle_rad:
            raise RobotdError(
                ErrorCode.VALIDATION,
                "angle_rad 超出执行包线",
                {
                    "field": "angle_rad",
                    "unit": _ANGLE_UNIT,
                    "max_abs_angle_rad": self._envelope.max_rotate_angle_rad,
                },
            )

    def check_execution(self, state: RobotStateStore) -> None:
        """链路与设备状态检查。必须在受理提交之前、且零运动帧之前完成。"""
        if not state.link_ready or state.esp32 is not DeviceStatus.READY:
            raise RobotdError(
                ErrorCode.LINK,
                "板侧链路未就绪，拒绝产生运动帧",
                {"link_ready": state.link_ready, "esp32": state.esp32.value},
            )

    def issue_start_gate(
        self,
        task: RobotTask,
        *,
        is_live: Callable[[], bool],
    ) -> MotionStartGate:
        """创建一个绑定当前 safety epoch 的启动许可。

        调用方必须在同一个受理临界区内创建 gate；``is_live`` 由 Task Executive
        提供，读取权威任务的 running 状态与链路状态。
        """
        epoch = self._epoch()
        return MotionStartGate(
            task_id=task.task_id,
            can_run=lambda: self._epoch() == epoch and is_live(),
        )

    def note_stop(self) -> None:
        """Safety Stop 递增 epoch：所有旧 gate 立即失效，哪怕还没被显式撤销。"""
        with self._epoch_lock:
            self._stop_epoch += 1

    def _epoch(self) -> int:
        with self._epoch_lock:
            return self._stop_epoch


def _finite(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise RobotdError(ErrorCode.VALIDATION, f"{field} 必须是数字", {"field": field}) from None
    if not math.isfinite(number):
        raise RobotdError(ErrorCode.VALIDATION, f"{field} 必须是有限数值", {"field": field})
    return number
