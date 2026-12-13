"""Composition Root：装配、启动关闭与设备注入。

App 只做三件事：

1. 把配置、时钟、板侧、调度器、音频桥装配成进程内对象图；
2. 启动/关闭的生命周期与组件逆序回收（关机先走停止路径）；
3. 把设备对象注入到需要它的模块（板侧 → Task Executive / Safety，语音桥 → AudioRuntime）。

任务转移在 ``robotd.task``，停止策略在 ``robotd.safety``，音频事实在
``robotd.core.audio_runtime``，标定在 ``robotd.device.calibration``。这里不实现业务策略。

## 明确未实现的部分

板侧适配（R07/R11）、控制隔离（R02）、感知（R15）。
本模块**不伪造**这些：``board`` 为 None 时状态里 ``devices.esp32`` 保持 ``unknown``/``starting``，
能力表里对应项报 ``E_UNAVAILABLE``。这是「宁可明确报错，也不返回虚假完成」的落点。
"""

from __future__ import annotations

import logging
import math
import os
import signal
import socket
import sys
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import FrameType
from typing import Any, Callable, Mapping

from . import PROTO_VERSION, SERVICE_NAME, __version__
from .capabilities import Registry
from .config import Config
from .core.announce import PAUSE_EXPIRED_TEXT
from .core.audio_runtime import (
    DEFAULT_BARGE_IN_ERLE_FLOOR_DB,
    DEFAULT_BARGE_IN_ERLE_MARGIN_DB,
    AudioRuntime,
)
from .core.errors import ErrorCode, RobotdError
from .core.kernel import EventKernel
from .core.state import RobotStateStore
from .core.types import DeviceStatus, now_ms
from .device.calibration import CalibrationService
from .device.motion import SerialMotion
from .input.router import VoiceInputRouter
from .interfaces.ports import BoardPort, Clock, MotionEpisodePort
from .motion.arbiter import ResourceArbiter
from .motion.fake import FakeMotion
from .motion.guard import MotionEnvelope, RuntimeGuard
from .safety.stop import StopCoordinator
from .safety.causes import StopCause
from .task.executive import TaskExecutive

log = logging.getLogger("robotd.app")


class SystemClock:
    def now_ms(self) -> int:
        return now_ms()

    def monotonic_ns(self) -> int:
        import time

        return time.monotonic_ns()


@dataclass
class AppInfo:
    name: str = SERVICE_NAME
    version: str = __version__
    contract_version: int = 1


def _parse_board_calibration(payload: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """解析板侧 ``hello`` / ``boot`` 的单位换算字段，返回 ``(缓存, 失败原因)``。

    ``steps_per_m`` 是距离换算的硬前提；``wheelbase_mm`` / ``calib_source`` 可以
    缺省（窄替身只回 steps），但出现就必须合法。任何不合法都返回 ``None``，让
    调用方清空缓存——带着旧值继续换算，等于把板子的真实步数说错。
    """
    raw_steps = payload.get("steps_per_m")
    try:
        steps_per_m = float(raw_steps)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None, f"steps_per_m 缺失或不是数值（{raw_steps!r}）"
    if not math.isfinite(steps_per_m) or steps_per_m <= 0:
        return None, f"steps_per_m 必须是有限正数（{raw_steps!r}）"

    wheelbase_mm: float | None = None
    raw_wheelbase = payload.get("wheelbase_mm")
    if raw_wheelbase is not None:
        try:
            wheelbase_mm = float(raw_wheelbase)
        except (TypeError, ValueError):
            return None, f"wheelbase_mm 不是数值（{raw_wheelbase!r}）"
        if not math.isfinite(wheelbase_mm) or wheelbase_mm <= 0:
            return None, f"wheelbase_mm 必须是有限正数（{raw_wheelbase!r}）"

    calib_source = payload.get("calib_source")
    if calib_source is not None and (not isinstance(calib_source, str) or not calib_source):
        return None, f"calib_source 必须是非空字符串（{calib_source!r}）"

    return {
        "steps_per_m": steps_per_m,
        "wheelbase_mm": wheelbase_mm,
        "calib_source": calib_source,
    }, None


class App:
    """一个 robotd 进程的全部可观测状态都在这里。"""

    def __init__(
        self,
        config: Config,
        *,
        clock: Clock | None = None,
        board: BoardPort | None = None,
        instance_id: str | None = None,
        schedule: Callable[[int, Callable[[], None]], Any] | None = None,
    ) -> None:
        self.config = config.validate()
        self.clock: Clock = clock or SystemClock()
        self.board = board
        #: 最近一次设备级失败（串口打开/hello）。进 health，也解释能力为何被拒。
        self.board_error: str | None = None
        #: 最近一次板侧 hello / boot 回读的标定事实；串口 Motion 用它把米/角度换成
        #: 板侧步数。复位后 ``boot`` 刷新它；载荷坏时清空，绝不沿用旧值。
        self._board_calibration: dict[str, Any] | None = None
        #: 当前 Motion 端口：--sim 用 FakeMotion，真机用 SerialMotion；都没有则为 None。
        self._motion_port: MotionEpisodePort | None = None
        self.serial_motion: SerialMotion | None = None
        self.instance_id = instance_id or f"robotd-{uuid.uuid4().hex[:8]}"
        self.info = AppInfo()

        # ------------------------------------------------ 状态与事件内核
        self.state = RobotStateStore(
            robot_id=config.robot_id,
            transport=config.transport_kind,
        )
        if board is not None:
            self.state._apply_link(DeviceStatus.STARTING)
        self.kernel = EventKernel(
            state=self.state,
            instance_id=self.instance_id,
            event_log_max=config.event_log_max,
        )
        self.registry = Registry()

        # ------------------------------------------------ 逻辑资源与任务
        self.motion = ResourceArbiter()
        self.guard = RuntimeGuard(
            MotionEnvelope(
                max_distance_m=config.max_move_distance_m,
                max_speed_mps=config.max_speed_mps,
                max_rotate_angle_rad=config.max_rotate_angle_rad,
            )
        )
        self.tasks = TaskExecutive(
            self.kernel,
            self.motion,
            guard=self.guard,
            clock=self.clock,
            board=lambda: self.board,
            # GH-87：受理 + 首次 start 的原子性由 Task Executive 内的 gate 保证；
            # 实际 start 在任务锁外执行。这里只提供端口；fake/serial 在装配阶段设置。
            motion=lambda: self._motion_port,
            pause_max_seconds=config.pause_max_seconds,
            schedule=schedule,
            announcer=self,
            device_error=lambda: self.board_error,
        )
        #: 离线纵向链的 fake Motion（仅 --sim）。真机运动适配由
        #: ``attach_serial_board()`` 装配；没有端口时 task_submit 明确 503/E_UNAVAILABLE。
        self.fake_motion: FakeMotion | None = (
            FakeMotion(emit=self.kernel.emit, on_motion_event=self.tasks.handle_motion_event)
            if self.config.sim
            else None
        )
        self._motion_port = self.fake_motion

        # ------------------------------------------------ 音频
        # 门限的生效值与「是否被显式覆盖」一起交给运行时：真机上直接看
        # GET /v1/audio/state 就知道判据跑在什么门限下（GH-6 D2）。
        overridden = tuple(
            name
            for name, value, default in (
                ("margin", config.barge_in_erle_margin_db, DEFAULT_BARGE_IN_ERLE_MARGIN_DB),
                ("floor", config.barge_in_erle_floor_db, DEFAULT_BARGE_IN_ERLE_FLOOR_DB),
            )
            if value != default
        )
        self.audio = AudioRuntime(
            emit=self._audio_emit,
            barge_in_erle_margin_db=config.barge_in_erle_margin_db,
            barge_in_erle_floor_db=config.barge_in_erle_floor_db,
            barge_in_erle_overridden=overridden,
            inter_utterance_ms=config.inter_utterance_ms,
            completion=self.tasks,
        )

        # ------------------------------------------------ 安全与设备
        self.safety = StopCoordinator(
            kernel=self.kernel,
            tasks=self.tasks,
            audio=self.audio,
            state=self.state,
            clock=self.clock,
            board=lambda: self.board,
        )
        # GH-88：Safety Word 与本地命令路由属于 robotd；AudioRuntime 只把 partial/
        # final 事实转进来。停止仍只调用 SafetyStop.request_stop() 这一条路径。
        self.input = VoiceInputRouter(
            tasks=self.tasks,
            request_stop=self.safety.request_stop,
            emit=self._audio_emit,
            schedule=schedule,
        )
        self.audio.attach_input(self.input)
        self.calibration = CalibrationService()

        self._components: list[tuple[str, Any]] = []
        self._started = False
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        #: HTTP 传输层（R09）由调用方装配后挂上，便于健康/诊断读取连接数
        self.transport: Any | None = None
        # 注入板（测试或旧装配）在非 --sim 下也自动接上串口 Motion；生产入口仍走
        # attach_serial_board() 构造并打开串口。
        if self.board is not None and not self.config.sim:
            self._install_serial_motion(self.board)

    # ------------------------------------------------------------ 音频端口
    def _audio_emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """语音运行时的唯一写入口：所有语音状态变化都经内核 emit（ADR-0006）。"""
        try:
            self.kernel.emit(event_type, payload)
        except Exception:  # noqa: BLE001
            log.warning("语音事件 %s 处理失败", event_type, exc_info=True)

    def announce_pause_expired(self) -> bool:
        """``SystemAnnouncer`` 端口：暂停超时的固定模板播报。

        返回是否真的交给了 TTS：音频桥不可用时返回 False，由
        ``task.pause_expired.announced`` 如实记录——**不伪造已播报**。
        """
        try:
            resp = self.audio.new_response(task_id=None, kind="pause_expired")
            self.audio.speak(resp, text=PAUSE_EXPIRED_TEXT)
            return True
        except Exception:  # noqa: BLE001
            log.warning("暂停超时提示未能播报（音频桥不可用）", exc_info=True)
            return False

    # ------------------------------------------------------------ 工具
    def _register_component(self, name: str, component: Any) -> None:
        self._components.append((name, component))

    def _close_components(self) -> None:
        """逆序回收。**单个组件关闭失败不阻断其它组件**——关机路径必须走完。"""
        while self._components:
            name, comp = self._components.pop()
            close = getattr(comp, "close", None)
            if close is None:
                continue
            try:
                close()
            except Exception:  # noqa: BLE001
                log.warning("关闭组件 %s 失败", name, exc_info=True)

    # ------------------------------------------------------------ 健康与状态
    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "service": self.info.name,
            "version": self.info.contract_version,
            "instance_id": self.instance_id,
            # 线协议构建标识：只用于追溯「这一版 robotd 对着哪一版固件」，不参与握手或放行。
            "protocol": PROTO_VERSION,
            "transport": self.config.transport_kind,
            "esp32": self.state.esp32.value,
            "mode": self.state.mode.value,
            "device_error": self.board_error,
            "pid": os.getpid(),
            "implementation_version": self.info.version,
        }

    def snapshot(self) -> dict[str, Any]:
        return self.kernel.snapshot()

    @property
    def steps_per_m(self) -> float | None:
        """最近一次板侧 ``hello`` / ``boot`` 回读的每米步数；无有效标定时为 None。"""
        calibration = self._board_calibration
        return None if calibration is None else calibration["steps_per_m"]

    @property
    def wheelbase_mm(self) -> float | None:
        """最近一次板侧 ``hello`` / ``boot`` 回读的轴距；无有效标定时为 None。"""
        calibration = self._board_calibration
        return None if calibration is None else calibration["wheelbase_mm"]

    @property
    def board_calibration(self) -> dict[str, Any] | None:
        """板侧标定缓存的只读快照（诊断用，不代表公开标定成功）。"""
        return None if self._board_calibration is None else dict(self._board_calibration)

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """启动。

        顺序是刻意的：先建立「板侧链路」，再宣告就绪。任一步失败都**不留下半初始化进程**。
        """
        with self._lock:
            if self._started:
                return
            try:
                self._start_board_link()
                self._started = True
                # 只有**真的握手成功**才发 device.ready。没有板侧时保持 starting，
                # 不为了「状态好看」编一个就绪事件。
                if self.state.esp32 is DeviceStatus.READY:
                    self.kernel.emit(
                        "device.ready",
                        device="esp32",
                        firmware=self.state.firmware,
                        after="connect",
                    )
            except Exception:
                # 部分初始化清理：已经拉起的子进程/句柄必须回收，再抛出
                log.error("启动失败，回收已初始化组件", exc_info=True)
                self._close_components()
                raise

    def attach_sim_board(self, board: BoardPort | None = None) -> None:
        """装配仿真板（``--sim``）。

        **设备对象只由 Composition Root 构造**：生产入口调用本方法时不传对象，
        由这里构造 ``SimBoard``；测试可以注入自己的替身。

        板侧主动上报（复位/断链）→ 经 ``on_event`` → Safety 编排/内核 ``emit()``，
        **不让板侧直接改状态**：状态只有内核一个写入点。仿真板与真机走同一个
        ``boot`` → ``device.reset`` / 标定刷新入口。
        """
        if board is None:
            from .device.sim import SimBoard

            board = SimBoard()
        self.board = board
        if hasattr(board, "set_event_handler"):
            board.set_event_handler(self._board_event)  # type: ignore[attr-defined]
        elif hasattr(board, "_on_event"):
            board._on_event = self._board_event  # type: ignore[attr-defined]
        self._motion_port = self.fake_motion
        log.info("已装配仿真板（--sim）：无硬件，不驱动电机")

    def attach_serial_board(
        self,
        board: BoardPort | None = None,
        *,
        open_fn: Callable[[str, int, float], Any] | None = None,
    ) -> None:
        """装配真机串口板与 Serial Motion（非 ``--sim``）。

        设备对象只在这里构造；打开失败不抛出到进程入口，而是进入可观测的
        ``error`` 状态并记录 ``board_error``，让 health 与本地 stop 仍可用。
        运动能力会因没有 Motion 端口明确返回 ``E_UNAVAILABLE``。
        """
        if board is None:
            from .device.serial import SerialBoard

            try:
                board = SerialBoard(
                    self.config.serial_port,
                    self.config.serial_baud,
                    open_fn=open_fn,
                )
            except RobotdError as exc:
                self._record_device_error(str(exc))
                return
        self._install_serial_motion(board)
        log.info("已装配串口板与 Serial Motion：%s", self.config.serial_port)

    def _install_serial_motion(self, board: BoardPort) -> None:
        """把板侧对象接到 Serial Motion；同一板重复调用是幂等的。"""
        if self.serial_motion is not None and self.board is board:
            return
        self.board = board
        if hasattr(board, "set_event_handler"):
            board.set_event_handler(self._board_event)  # type: ignore[attr-defined]
        elif hasattr(board, "_on_event"):
            board._on_event = self._board_event  # type: ignore[attr-defined]
        self.serial_motion = SerialMotion(
            board,
            steps_per_m=lambda: self.steps_per_m,
            wheelbase_mm=lambda: self.wheelbase_mm,
            heartbeat_hz=self.config.heartbeat_hz,
            board_reply_timeout_ms=self.config.board_reply_timeout_ms,
            emit=self.kernel.emit,
            on_motion_event=self.tasks.handle_motion_event,
        )
        self._motion_port = self.serial_motion
        self._register_component("motion", self.serial_motion)

    def _record_device_error(self, reason: str) -> None:
        """记录设备级失败：health 可见 + ``device.changed`` 事件，但不假装 ready。"""
        self.board = None
        self.serial_motion = None
        self._motion_port = None
        self.board_error = reason
        self.state._apply_link(DeviceStatus.ERROR)
        self.state.recompute_mode()
        try:
            self.kernel.emit(
                "device.changed",
                device="esp32",
                state=DeviceStatus.ERROR.value,
                reason=reason,
            )
        except Exception:  # noqa: BLE001 - 事件失败不能让进程起不来
            log.warning("记录 device.changed 失败", exc_info=True)
        log.error("板侧不可用：%s", reason)

    def _board_event(self, event_type: str, payload: dict[str, Any] | None) -> None:
        """板侧上报统一入口：运动事实进 Serial Motion，其余进 Safety 编排。"""
        body = dict(payload or {})
        if event_type == "boot":
            self._handle_board_boot(body)
            return
        if event_type in {"motion.done", "motion.aborted"}:
            motion = self.serial_motion
            if motion is not None and motion.handle_board_event(event_type, body):
                return
            log.warning("板侧 %s 没有匹配的 Serial Motion 动作，已忽略", event_type)
            return
        if event_type.startswith("motion."):
            # 板侧还有 motion.progress 等未进入公开事件登记表的推送：不把未登记事件
            # 塞进内核，也不用它升级任务终态/物理达成。
            log.debug("板侧 %s 未映射到公开契约，已忽略", event_type)
            return
        self.safety.handle_board_event(event_type, body)

    def _handle_board_boot(self, payload: dict[str, Any]) -> None:
        """板侧 ``boot``（板侧私有事实）→ 按公开契约构造 ``device.reset``。

        这里只翻译 ``boot`` 这一个线协议事实，不建立 board→public 映射层，也不把
        ``boot`` 原名塞进公开事件流。标定缓存随载荷刷新；载荷缺失/非法时清空缓存
        并留 warning，位姿仍按复位作废——USB-CDC 复位不会重跑 ``hello``，旧值是错的。

        板复位必须**结束旧动作**（persona 架构 §9.2，``device.reset`` 契约 notes）：
        复位清掉了板侧步数，旧动作不会再有可信的 ``motion.done``；不收尾就会永远
        ``running``、一直占着 ``base_motion``，还把心跳继续发给一块刚重启的板子。
        """
        calibration, problem = _parse_board_calibration(payload)
        if calibration is None:
            self._board_calibration = None
            log.warning(
                "板侧 boot 标定载荷缺失或非法（%s）：已清空标定缓存，位姿按复位作废，"
                "运动换算在重新提供有效 steps_per_m 前不可用",
                problem,
            )
        else:
            self._board_calibration = calibration
            log.info(
                "板侧 boot：标定缓存刷新 steps_per_m=%s wheelbase_mm=%s calib_source=%s",
                calibration["steps_per_m"],
                calibration["wheelbase_mm"],
                calibration["calib_source"],
            )

        reset: dict[str, Any] = {"device": "esp32", "pose_valid": False, "odometry_reset": True}
        firmware = payload.get("fw")
        if isinstance(firmware, str) and firmware:
            reset["firmware"] = firmware
        self.safety.handle_board_event("device.reset", reset)
        self.tasks.interrupt_motion_tasks(reason="board_reset")

    def _start_board_link(self) -> None:
        """建立板侧链路。

        串口打开失败已在装配阶段进入可观测 ``error``；这里只对已打开的板执行
        ``hello``，并回读 ``steps_per_m`` 作为单位换算事实。**不做假握手**。
        """
        if self.board is None:
            if not self.config.sim:
                log.warning("板侧未就绪：状态保持 %s（%s）", self.state.esp32.value, self.board_error)
            return
        # 先登记再握手：hello 失败时启动清理也必须关掉已打开的串口。
        self._register_component("board", self.board)
        try:
            info = self.board.request("hello", {}, timeout_ms=1500)
        except Exception as exc:  # noqa: BLE001
            self.state._apply_link(DeviceStatus.LOST)
            raise RobotdError(
                ErrorCode.LINK,
                f"板侧 hello 失败：{exc}",
                {"transport": self.config.transport_kind},
            ) from exc
        firmware = None
        if isinstance(info, dict):
            firmware = info.get("fw")
        # 单机单固件（#112）：hello 不协商协议版本，也没有版本分支。板子回的
        # ``proto`` 只是构建追溯，不参与启动放行——两侧同仓发布、人工刷写，
        # 「host 比板新」不是本系统需要存活的状态。
        raw_steps = info.get("steps_per_m") if isinstance(info, dict) else None
        if raw_steps is not None or not self.config.sim:
            calibration, problem = _parse_board_calibration(info if isinstance(info, dict) else {})
            if calibration is None:
                raise RobotdError(
                    ErrorCode.UNAVAILABLE,
                    f"板侧 hello 未提供有效的 steps_per_m，无法把米换算成板侧步数：{problem}",
                    {"transport": self.config.transport_kind, "field": "steps_per_m"},
                ) from None
            self._board_calibration = calibration
        self.state._apply_link(DeviceStatus.READY, firmware)

    def attach_audio_bridge(self, app_path: Path, *, locale: str = "zh_CN", aec: bool = False) -> None:
        """装配常驻语音桥（R14 / ADR-0011）。

        **桥起不来不能让 robotd 起不来**：语音是附加能力，起不来就如实记 ``lost`` +
        原因，`audio.state` 反映真实状态，其余能力（运动、停止）不受影响。
        这比「语音一坏整个守护进程拒绝启动」安全得多——CPU 失控时用户还要能按停止。
        """
        from .device.audio_bridge import AudioBridge, AudioBridgeUnavailable

        bridge = AudioBridge(
            app_path=app_path,
            work_dir=resolve_work_dir(self.config),
            locale=locale,
            on_event=self.audio.handle_bridge_event,
            aec=aec,
        )
        self.audio.attach(bridge)
        try:
            bridge.start()
        except AudioBridgeUnavailable as exc:
            log.warning("语音桥未就绪：%s", exc)
            self.state._apply_device("audio", "lost")
            self._audio_emit("device.lost", {"device": "audio", "reason": str(exc)})
            # 桥句柄留着：/v1/audio/state 要能报出原因，重新拉起也走同一个对象
            self._register_component("audio_bridge", bridge)
            return
        self.state._apply_device("audio", "ready")
        self._audio_emit(
            "device.ready",
            {
                "device": "audio",
                "reason": "bridge",
                "format": bridge.ready_info.get("asr_format") if bridge.ready_info else None,
            },
        )
        self._register_component("audio_bridge", bridge)
        log.info("语音桥就绪：%s", bridge.ready_info)

    # ------------------------------------------------------------ 调试旁路
    def debug_board_request(self, op: str, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        """调试旁路：直接向板侧发请求。

        **不进公开工具面**，且只在 ``--debug`` 下注册路由。这里仍校验 ``op`` 形状，
        避免把它变成任意串口注入入口。
        """
        if not self.config.debug:
            raise RobotdError(ErrorCode.DEBUG_OFF, "调试旁路未开启（需 --debug 启动）")
        if self.board is None:
            raise RobotdError(ErrorCode.UNAVAILABLE, "无板侧适配（R11 未完成）")
        if not op.replace("_", "").isalnum() or len(op) > 32:
            raise RobotdError(ErrorCode.VALIDATION, f"op 形状不合法：{op!r}")
        bounded = max(50, min(int(timeout_ms), 5000))
        result = self.board.request(op, dict(args), timeout_ms=bounded)
        return {"ok": True, "op": op, "result": result, "timeout_ms": bounded}

    def shutdown(self) -> None:
        """关机：**先停止运动**，再回收组件。幂等。"""
        if self._stopping.is_set():
            return
        self._stopping.set()
        try:
            # 有序关闭也是“桥/宿主退出”这一类停止。
            self.safety.request_stop(
                cause=StopCause.BRIDGE_EXIT,
                detail="robotd 正在关闭，停止运动",
            )
        except Exception:  # noqa: BLE001
            log.warning("关机停止路径失败", exc_info=True)
        self._close_components()
        log.info("robotd 已关闭")

    def install_signal_handlers(self) -> None:
        """SIGINT/SIGTERM → shutdown。只在主线程可用。"""

        def _handler(signum: int, _frame: FrameType | None) -> None:
            log.info("收到信号 %s，开始有序关闭", signal.Signals(signum).name)
            self.shutdown()
            raise SystemExit(0)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handler)
            except ValueError:  # 非主线程
                log.debug("跳过信号 %s（非主线程）", sig)


def resolve_work_dir(config: Config) -> Path:
    """运行产物目录：默认 ``<项目根>/work``，可由配置覆盖。

    「项目根」按包位置推断（``robotd/src/robotd`` → 上三层），与旧 TS 实现的
    ``HERE/../..`` 是同一条约定；但**不把它写进任何对外字段**。
    """
    if config.work_dir:
        return Path(config.work_dir).expanduser().resolve()
    return Path(__file__).resolve().parents[3] / "work"


def setup_logging(*, json: bool, level: int = logging.INFO) -> None:
    stream = sys.stderr
    if json:
        import json as _json

        class JsonFormatter(logging.Formatter):
            def format(self, record: logging.LogRecord) -> str:
                return _json.dumps(
                    {
                        "t": round(record.created, 3),
                        "level": record.levelname,
                        "src": record.name,
                        "msg": record.getMessage(),
                    },
                    ensure_ascii=False,
                )

        handler: logging.Handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
    else:
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("[%(name)s] %(message)s"))

    root = logging.getLogger("robotd")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


def bind_listener(config: Config) -> socket.socket:
    """创建回环监听 socket（不 accept）。HTTP 传输层在 R09 接上。"""
    from .config import resolve_bind_address

    family, sockaddr = resolve_bind_address(config.bind, config.http_port)
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(sockaddr)
    except OSError as exc:
        sock.close()
        raise RobotdError(
            ErrorCode.INTERNAL,
            f"无法绑定 {config.bind}:{config.http_port}：{exc.strerror or exc}",
        ) from exc
    sock.listen(64)
    return sock


def utcstamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
