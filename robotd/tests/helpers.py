"""可控时钟与仿板：让单元测试不需要真实时间、相机、Metal、麦克风或串口。"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from robotd import PROTO_VERSION


class FakeClock:
    """可推进的时钟。``now_ms`` 与 ``monotonic_ns`` 同步推进，便于断言时间语义。"""

    def __init__(self, start_ms: int = 1_700_000_000_000) -> None:
        self._ms = start_ms

    def now_ms(self) -> int:
        return self._ms

    def monotonic_ns(self) -> int:
        return (self._ms - 1_700_000_000_000) * 1_000_000

    def advance(self, ms: int) -> None:
        self._ms += ms


class FakeSerial:
    """``pyserial.Serial`` 的最小替身：记录写出的字节，按行注入板侧应答。

    它不是「模拟位移」：只证明 host 写出的字节序列，不产生任何位置/步数事实。
    ``on_write`` 让测试按命令里的 ``id`` 回填应答；``read_error`` 注入读失败。
    """

    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.closed = False
        self.read_error: Exception | None = None
        self.write_error: Exception | None = None
        self.on_write: Callable[[bytes], None] | None = None
        self._incoming: queue.Queue[bytes] = queue.Queue()

    def write(self, data: bytes) -> int:
        raw = bytes(data)
        if self.write_error is not None:
            raise self.write_error
        self.writes.append(raw)
        if self.on_write is not None:
            self.on_write(raw)
        return len(raw)

    def readline(self) -> bytes:
        if self.read_error is not None:
            raise self.read_error
        try:
            return self._incoming.get(timeout=0.01)
        except queue.Empty:
            return b""

    def feed(self, line: bytes) -> None:
        self._incoming.put(line if line.endswith(b"\n") else line + b"\n")

    def feed_json(self, message: dict[str, Any]) -> None:
        self.feed(json.dumps(message, separators=(",", ":")).encode())

    def close(self) -> None:
        self.closed = True


def fake_serial_board(replies: dict[str, dict[str, Any]] | None = None):
    """建一个 ``SerialBoard``，串口是 ``FakeSerial``；默认对带 id 的命令回 ok。"""
    from robotd.device.serial import SerialBoard

    fake = FakeSerial()

    def on_write(raw: bytes) -> None:
        try:
            command = json.loads(raw.decode())
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if "id" not in command:
            return
        reply = (replies or {}).get(command.get("op"), {"ok": True, "data": {}})
        fake.feed_json({"id": command["id"], **reply})

    fake.on_write = on_write
    board = SerialBoard(
        "/dev/fake-serial",
        115200,
        open_fn=lambda _port, _baud, _timeout: fake,
        timeout_s=0.01,
    )
    return board, fake


class PseudoBoard:
    """POSIX 伪终端上的「板子」：按行读命令并回 ``ok`` 应答。

    比 ``FakeSerial`` 更接近现场：真的 pyserial、真的 tty 路径、真的字节流。
    它不做位移、不报步数，只记录命令；测试可以主动 ``push`` 板侧事件。
    """

    def __init__(self, *, steps_per_m: float = 8000.0, wheelbase_mm: float = 120.0) -> None:
        import tty

        self.master, self._slave = os.openpty()
        tty.setraw(self._slave)
        self.path = os.ttyname(self._slave)
        self.steps_per_m = float(steps_per_m)
        self.wheelbase_mm = float(wheelbase_mm)
        self.received: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._write_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        buffer = b""
        while not self._stop.is_set():
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                return
            if not chunk:
                continue
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                command = json.loads(line)
                self.received.append(command)
                if "id" not in command:
                    continue
                if command.get("op") == "hello":
                    data = {
                        "fw": "pty-2.0",
                        "proto": PROTO_VERSION,
                        "steps_per_m": self.steps_per_m,
                        "wheelbase_mm": self.wheelbase_mm,
                    }
                elif command.get("op") == "move":
                    steps = int(command.get("args", {}).get("left", 0))
                    data = {"steps": abs(steps), "eta_ms": 200}
                else:
                    data = {}
                self._send({"id": command["id"], "ok": True, "data": data})

    def _send(self, message: dict[str, Any]) -> None:
        with self._write_lock:
            os.write(self.master, (json.dumps(message, separators=(",", ":")) + "\n").encode())

    def push(self, event: str, payload: dict[str, Any]) -> None:
        self._send({"ev": event, **payload})

    def wait_for(self, predicate: Callable[[list[dict[str, Any]]], bool], timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate(self.received):
                return True
            time.sleep(0.005)
        return False

    def close(self) -> None:
        self._stop.set()
        for fd in (self.master, self._slave):
            try:
                os.close(fd)
            except OSError:
                pass
        self._thread.join(timeout=1)


@dataclass
class FakeBoard:
    """板侧适配的最小替身。

    ``fail_hello`` / ``fail_stop`` 用来验证「失败必须显式」这条纪律；
    ``calls`` 记录被下发的 op，供断言「没有盲目重发运动指令」。
    """

    kind: str = "sim"
    fail_hello: bool = False
    fail_stop: bool = False
    firmware: str = "sim-2.1"
    steps_per_m: float = 8000.0
    wheelbase_mm: float = 120.0
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    closed: bool = False
    event_handler: Callable[[str, dict[str, Any]], None] | None = field(default=None, repr=False)

    def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
        self.calls.append((op, dict(args or {})))
        if op == "hello":
            if self.fail_hello:
                raise TimeoutError("hello timeout")
            return {
                "fw": self.firmware,
                "proto": PROTO_VERSION,
                "caps": ["move", "stop"],
                "steps_per_m": self.steps_per_m,
                "wheelbase_mm": self.wheelbase_mm,
            }
        if op == "move":
            steps = abs(int((args or {}).get("left", 0)))
            return {"steps": steps, "eta_ms": 200}
        if op == "velocity":
            return {}
        raise AssertionError(f"测试替身没实现 op={op}")

    def notify(self, op: str, args: dict[str, Any] | None = None) -> None:
        self.calls.append((op, dict(args or {})))
        if op == "stop" and self.fail_stop:
            raise OSError("write failed")

    def close(self) -> None:
        self.closed = True

    def set_event_handler(self, handler: Callable[[str, dict[str, Any]], None] | None) -> None:
        self.event_handler = handler

    def push(self, event: str, payload: dict[str, Any]) -> None:
        if self.event_handler is not None:
            self.event_handler(event, payload)


class PendingReply:
    """``ScriptedBoard.begin_request()`` 的应答句柄：可立即返回、报错或阻塞等待放行。"""

    def __init__(
        self,
        *,
        request_id: int,
        result: dict[str, Any] | None = None,
        error: Exception | None = None,
        block: bool = False,
    ) -> None:
        self.request_id = request_id
        self.result = result or {}
        self.error = error
        self.block = block
        self.released = threading.Event()

    def wait(self, timeout_ms: int = 500) -> dict[str, Any]:
        if self.block:
            assert self.released.wait(5), "测试未放行 move 应答"
        if self.error is not None:
            raise self.error
        return self.result

    def release(self) -> None:
        self.released.set()


class ScriptedBoard:
    """带 id 应答与板侧推送的串口替身；不模拟位移。

    M0 纵向链（GH-89/GH-90）共用的 fake transport：

    - ``frames`` 记录 host 写出的每一帧（``move`` / ``velocity`` / ``stop``），
      是「停止后不再落帧」与「失败零帧」的直接证据；
    - ``push()`` 扮演板侧主动推送（``motion.done`` / ``motion.aborted`` /
      ``device.lost``），不经过任何 host 侧推测；
    - ``write_error`` 模拟「字节没写出」的串口写失败：请求在记录帧**之前**抛错，
      因此 ``motion_frames()`` 保持为空；
    - ``move_error`` 模拟「已写出但应答失败」（超时/链路），对应一次已写出的
      ``move`` 尝试，调用方必须如实记账，不得当成运动发生。
    """

    kind = "serial"

    def __init__(
        self,
        *,
        steps_per_m: float = 8000.0,
        wheelbase_mm: float | None = 120.0,
        move_error: Exception | None = None,
        write_error: Exception | None = None,
        block_move_reply: bool = False,
    ) -> None:
        self.steps_per_m = float(steps_per_m)
        self.wheelbase_mm = None if wheelbase_mm is None else float(wheelbase_mm)
        self.move_error = move_error
        self.write_error = write_error
        self.block_move_reply = block_move_reply
        self.frames: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        #: 每次请求分配的 id：(op, id)。测试用它把 id 回填进板侧推送，
        #: 模拟 FW ``poc-2.2`` 起「动作事实带回发起它的命令 id」。
        self.request_ids: list[tuple[str, int]] = []
        self._next_id = 0
        self._handler: Callable[[str, dict[str, Any]], None] | None = None
        self._pending: PendingReply | None = None
        self._lock = threading.Lock()

    def _alloc_id(self, op: str) -> int:
        with self._lock:
            self._next_id += 1
            self.request_ids.append((op, self._next_id))
            return self._next_id

    def last_request_id(self, op: str) -> int:
        """最近一次 ``op`` 请求的 id；没有就报错（测试不该凭空造 id）。"""
        with self._lock:
            for seen_op, request_id in reversed(self.request_ids):
                if seen_op == op:
                    return request_id
        raise AssertionError(f"ScriptedBoard 没有发出过 {op} 请求")

    def set_event_handler(self, handler: Callable[[str, dict[str, Any]], None] | None) -> None:
        self._handler = handler

    def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any:
        if self.write_error is not None and op != "hello":
            raise self.write_error
        self._alloc_id(op)
        with self._lock:
            self.frames.append((op, dict(args or {})))
        if op == "hello":
            data = {"fw": "scripted-2.0", "proto": PROTO_VERSION, "steps_per_m": self.steps_per_m}
            if self.wheelbase_mm is not None:
                data["wheelbase_mm"] = self.wheelbase_mm
            return data
        if op == "move":
            if self.move_error is not None:
                raise self.move_error
            return {"steps": abs(int((args or {}).get("left", 0))), "eta_ms": 200}
        if op == "velocity":
            return {}
        raise AssertionError(f"unexpected request op={op}")

    def begin_request(
        self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500
    ) -> PendingReply:
        if self.write_error is not None:
            # 串口写失败：字节没有离开 host，因此不记录任何帧。
            raise self.write_error
        request_id = self._alloc_id(op)
        with self._lock:
            self.frames.append((op, dict(args or {})))
        pending = PendingReply(
            request_id=request_id,
            result={"steps": abs(int((args or {}).get("left", 0))), "eta_ms": 200},
            error=self.move_error,
            block=self.block_move_reply,
        )
        with self._lock:
            self._pending = pending
        return pending

    def release_move_reply(self) -> None:
        assert self._pending is not None
        self._pending.release()

    def notify(self, op: str, args: dict[str, Any] | None = None) -> None:
        if self.write_error is not None:
            raise self.write_error
        with self._lock:
            self.frames.append((op, dict(args or {})))

    def push(self, event: str, payload: dict[str, Any]) -> None:
        assert self._handler is not None
        self._handler(event, payload)

    def lose_link(self) -> None:
        self.push("device.lost", {"device": "esp32", "reason": "device_lost"})

    def close(self) -> None:
        self.closed = True

    def motion_frames(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            return [(op, dict(args)) for op, args in self.frames if op in {"move", "velocity"}]

    def op_frames(self, op: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(args) for frame_op, args in self.frames if frame_op == op]
