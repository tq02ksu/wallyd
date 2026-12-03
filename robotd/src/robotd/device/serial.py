"""真机串口适配（GH-89）。

线协议沿用 ``docs/communication-protocol.md`` 的 JSON-Lines：

    命令    {"id":7,"op":"move","args":{"left":2400,"right":2400,"speed":0.15}}
    应答    {"id":7,"ok":true,"data":{...}}
    失败    {"id":7,"ok":false,"err":{"code":"E_BUSY","msg":"..."}}
    推送    {"ev":"motion.done","steps":2400,"ts":123456}
    stop    {"op":"stop"}            ← 无 id：契约规定的最高优先级命令

纪律：

- **打开失败必须显式**：抛 ``E_UNAVAILABLE`` 并带可读原因（设备不存在/权限不足/不是设备/
  pyserial 缺失），绝不静默假装链路可用。
- **单位换算不在本模块猜**：本模块只发调用方给的板侧参数；用户意图到步数的换算属于
  ``robotd.device.motion.SerialMotion``。
- **不做重发**：物理动作超时只报超时，不自动重发。
- 读线程只做两件事：把带 id 的应答交回等待者、把板侧推送转交事件处理器。它不修改
  任何 RobotState/RobotTask/ActionEpisode。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable, Protocol

from ..core.errors import ErrorCode, RobotdError

log = logging.getLogger("robotd.device.serial")

EventHandler = Callable[[str, dict[str, Any]], None]


class SerialPortLike(Protocol):
    """``pyserial.Serial`` 在本模块用到的形状（测试用 ``FakeSerial`` 实现同一份）。"""

    def write(self, data: bytes) -> int: ...

    def readline(self) -> bytes: ...

    def close(self) -> None: ...


# ---------------------------------------------------------------- 帧
def encode_request(request_id: int, op: str, args: dict[str, Any] | None = None) -> bytes:
    """一条带 id 的命令帧。紧凑分隔符让字节级断言可读、稳定。"""
    message = {"id": int(request_id), "op": op, "args": dict(args or {})}
    return (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def encode_stop() -> bytes:
    """停机帧：**没有 id**，板侧不等队列、不关联应答（契约 §3.1）。"""
    return (json.dumps({"op": "stop"}, separators=(",", ":")) + "\n").encode("utf-8")


def _describe_open_error(exc: BaseException) -> str:
    """把 pyserial/OS 的异常翻成现场能直接行动的原因。"""
    text = str(exc)
    if isinstance(exc, FileNotFoundError) or "No such file or directory" in text or "[Errno 2]" in text:
        return "设备不存在"
    if isinstance(exc, PermissionError) or "Permission denied" in text or "[Errno 13]" in text:
        return "权限不足（检查设备属主/组或系统授权）"
    if isinstance(exc, IsADirectoryError) or "Is a directory" in text or "[Errno 21]" in text:
        return "路径不是串口设备（是目录）"
    return text or type(exc).__name__


def _open_pyserial(
    port: str,
    baud: int,
    timeout_s: float,
    boot_wait_s: float = 2.0,
) -> SerialPortLike:
    try:
        import serial  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - 依赖存在时不会走到
        raise RobotdError(
            ErrorCode.UNAVAILABLE,
            "缺少 pyserial：真机串口需要 `pip install pyserial`（或安装 robotd[serial]）",
            {"port": port},
        ) from exc
    # 写必须短而有界：stop 的 revoke 与最后一帧写共用 gate，不能容忍长阻塞写。
    ser = serial.Serial(
        port=port,
        baudrate=int(baud),
        timeout=float(timeout_s),
        write_timeout=0.2,
    )
    # 本板 DTR/RTS 经三极管接 EN/IO0：任一为高都会把 ESP32 按在复位/下载态。
    # pyserial 打开后默认可能置位，必须显式拉低；这与刷写工具使用的 pyshim 口径一致。
    # 不拉低的表现：hello 超时、板侧固件根本没运行、ENA 悬空导致电机保持电流。
    try:
        ser.dtr = False
        ser.rts = False
    except (AttributeError, OSError):  # 某些平台/驱动不暴露这两条控制线
        log.warning("串口 %s 不支持显式拉低 DTR/RTS，板子可能停在复位态", port)
    # 拉低 DTR/RTS 会把板子从复位态放出来，但 bootloader + MicroPython 启动要 ~1s。
    # hello 若在这之前发出去会被 bootloader 丢掉，表现为“板子明明活着却 hello 超时”。
    # 读到 boot 行就提前返回；板子本来就在跑时最多等 boot_wait_s。
    if boot_wait_s > 0:
        deadline = time.monotonic() + boot_wait_s
        while time.monotonic() < deadline:
            line = ser.readline()
            if not line:
                continue
            if b"Robot Server v2" in line or b'"ev": "boot"' in line:
                break
        try:
            ser.reset_input_buffer()
        except (AttributeError, OSError):
            pass
    return ser


def _map_board_code(raw: Any) -> ErrorCode:
    try:
        return ErrorCode(str(raw))
    except ValueError:
        return ErrorCode.BOARD


class _Pending:
    __slots__ = ("event", "reply")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.reply: dict[str, Any] | None = None


class PendingReply:
    """``begin_request`` 的返回值：写入已经发生，等待应答由调用方决定何时发生。

    这样运动适配可以把有界写放在 ``MotionStartGate.emit_frame()`` 里，把可能较慢的
    板侧应答等待放在 gate 外；stop 的 ``revoke()`` 不会被一次慢应答拖住。
    """

    def __init__(
        self,
        board: "SerialBoard",
        *,
        request_id: int,
        op: str,
        waiter: _Pending,
        timeout_ms: int,
    ) -> None:
        self._board = board
        self.request_id = request_id
        self.op = op
        self._waiter = waiter
        self.timeout_ms = max(1, int(timeout_ms))

    def wait(self, timeout_ms: int | None = None) -> Any:
        timeout_s = max(1, int(timeout_ms or self.timeout_ms)) / 1000.0
        if not self._waiter.event.wait(timeout_s):
            self._board._discard_pending(self.request_id)
            raise RobotdError(
                ErrorCode.TIMEOUT,
                f"板侧 {self.op} 应答超时（{int(timeout_s * 1000)}ms）；指令可能已执行，禁止自动重发",
                {"op": self.op, "timeout_ms": int(timeout_s * 1000)},
            )
        if self._waiter.reply is None:
            raise RobotdError(
                ErrorCode.LINK,
                f"串口链路丢失，{self.op} 未收到应答",
                {"op": self.op, "port": self._board.port_name},
            )
        reply = self._waiter.reply
        if reply.get("ok") is not True:
            err = reply.get("err") or {}
            board_code = err.get("code")
            raise RobotdError(
                _map_board_code(board_code),
                f"板侧拒绝 {self.op}：{err.get('msg') or board_code or '未知原因'}",
                {"op": self.op, "board_code": board_code},
            )
        return reply.get("data")


class SerialBoard:
    """``BoardPort`` 的真机实现：一行一条 JSON，应答按 id 关联。"""

    kind = "serial"

    def __init__(
        self,
        port: str,
        baud: int = 115200,
        *,
        on_event: EventHandler | None = None,
        timeout_s: float = 0.1,
        open_fn: Callable[[str, int, float], SerialPortLike] | None = None,
    ) -> None:
        if not port:
            raise RobotdError(ErrorCode.UNAVAILABLE, "串口路径为空", {"port": port})
        opener = open_fn or _open_pyserial
        try:
            self._port = opener(port, int(baud), float(timeout_s))
        except RobotdError:
            raise
        except Exception as exc:  # noqa: BLE001 - 任何打开失败都必须带原因上报
            reason = _describe_open_error(exc)
            raise RobotdError(
                ErrorCode.UNAVAILABLE,
                f"串口打不开（{port}）：{reason}",
                {"port": port, "reason": reason},
            ) from exc

        self.port_name = port
        self._on_event = on_event
        self._write_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._id = 0
        self._pending: dict[int, _Pending] = {}
        self._closed = threading.Event()
        self._lost = False
        self._reader = threading.Thread(target=self._read_loop, name="robotd-serial", daemon=True)
        self._reader.start()
        log.info("串口已打开：%s @ %s（等待 hello 握手）", port, baud)

    # ------------------------------------------------------------ BoardPort
    def set_event_handler(self, handler: EventHandler | None) -> None:
        """装配层在 App 建好之后注入上抛通道。"""
        self._on_event = handler

    def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
        pending = self.begin_request(op, args, timeout_ms=timeout_ms)
        return pending.wait(timeout_ms)

    def begin_request(
        self,
        op: str,
        args: dict[str, Any] | None = None,
        timeout_ms: int = 500,
    ) -> PendingReply:
        """写入一条带 id 的命令并登记等待者；**不等待应答**。"""
        if self._closed.is_set():
            raise RobotdError(ErrorCode.LINK, "串口已关闭，无法下发指令", {"op": op})
        if self._lost:
            raise RobotdError(ErrorCode.LINK, "串口链路已丢失，无法下发指令", {"op": op})

        with self._id_lock:
            self._id += 1
            request_id = self._id
        waiter = _Pending()
        with self._pending_lock:
            self._pending[request_id] = waiter
        try:
            self._write(encode_request(request_id, op, args))
        except BaseException:
            self._discard_pending(request_id)
            raise
        return PendingReply(self, request_id=request_id, op=op, waiter=waiter, timeout_ms=timeout_ms)

    def notify(self, op: str, args: dict[str, Any] | None = None) -> None:
        """单向通知。``stop`` 走无 id 帧：不等应答，也不与排队命令关联。"""
        if self._closed.is_set():
            return
        if op == "stop":
            self._write(encode_stop())
            return
        message = {"op": op, "args": dict(args or {})}
        self._write((json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode())

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self._port.close()
        except Exception:  # noqa: BLE001 - 关闭失败不阻断关机
            log.warning("关闭串口 %s 失败", self.port_name, exc_info=True)
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for waiter in pending:
            waiter.reply = None
            waiter.event.set()
        if self._reader.is_alive():
            self._reader.join(timeout=0.5)

    # ------------------------------------------------------------ 内部
    def _discard_pending(self, request_id: int) -> None:
        with self._pending_lock:
            self._pending.pop(request_id, None)

    def _write(self, frame: bytes) -> None:
        failure: Exception | None = None
        with self._write_lock:
            if self._closed.is_set():
                raise RobotdError(ErrorCode.LINK, "串口已关闭，无法写入")
            try:
                self._port.write(frame)
            except Exception as exc:  # noqa: BLE001
                failure = exc
        if failure is not None:
            # 不能持着写锁调用事件处理器：停止路径可能在这里再调 notify("stop")。
            self._mark_lost(f"写入失败：{failure}")
            raise RobotdError(
                ErrorCode.LINK,
                f"写入串口失败：{failure}",
                {"port": self.port_name},
            ) from failure

    def _read_loop(self) -> None:
        # 缓冲区按**完整行**切分：readline 在超时时可能返回半行，半行不是一条消息。
        buffer = b""
        while not self._closed.is_set():
            try:
                raw = self._port.readline()
            except Exception as exc:  # noqa: BLE001
                self._mark_lost(f"读取失败：{exc}")
                return
            if not raw:
                time.sleep(0.005)
                continue
            buffer += raw if isinstance(raw, bytes) else str(raw).encode("utf-8", "replace")
            while b"\n" in buffer:
                chunk, buffer = buffer.split(b"\n", 1)
                self._handle_line(chunk)

    def _handle_line(self, chunk: bytes) -> None:
        line = chunk.decode("utf-8", "replace").strip()
        if not line:
            return
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            log.warning("串口收到非 JSON 行（已忽略）：%r", line[:200])
            return
        if not isinstance(message, dict):
            return
        if isinstance(message.get("ev"), str):
            self._emit_push(message)
        elif "id" in message:
            self._deliver(message)

    def _deliver(self, message: dict[str, Any]) -> None:
        try:
            request_id = int(message["id"])
        except (TypeError, ValueError):
            log.warning("串口应答 id 不是整数（已忽略）：%r", message.get("id"))
            return
        with self._pending_lock:
            waiter = self._pending.pop(request_id, None)
        if waiter is None:
            # 迟到/重复应答：不关联任何请求，也不制造新事实
            log.debug("忽略无等待者的应答 id=%s", request_id)
            return
        waiter.reply = message
        waiter.event.set()

    def _emit_push(self, message: dict[str, Any]) -> None:
        event_type = str(message["ev"])
        payload = {k: v for k, v in message.items() if k != "ev"}
        handler = self._on_event
        if handler is None:
            log.debug("板侧推送 %s 没有接收者（已丢弃）", event_type)
            return
        try:
            handler(event_type, payload)
        except Exception:  # noqa: BLE001 - 推送处理失败不能杀死读线程
            log.warning("处理板侧推送 %s 失败", event_type, exc_info=True)

    def _mark_lost(self, reason: str) -> None:
        """链路丢失只报一次：失败所有等待者，再上抛 ``device.lost``。"""
        with self._pending_lock:
            if self._lost:
                return
            self._lost = True
            pending = list(self._pending.values())
            self._pending.clear()
        for waiter in pending:
            waiter.reply = None
            waiter.event.set()
        log.error("串口链路丢失（%s）", reason)
        handler = self._on_event
        if handler is not None:
            try:
                handler("device.lost", {"device": "esp32", "reason": "device_lost"})
            except Exception:  # noqa: BLE001
                log.warning("上报 device.lost 失败", exc_info=True)
