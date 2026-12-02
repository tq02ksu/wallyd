#!/usr/bin/env python3
"""真机串口探针：只做协议层事实采集，不刷写、不改标定。

用途：为 #102 / #80 / #51 的真机时段提供**可复现的原始串口记录**——每条 TX/RX
都带时间戳，动作事实必须能看出它回带的是哪条命令的 ``id``。

安全默认：
- 默认只执行 ``hello`` + ``status``，不发任何动作；
- ``move`` / ``watchdog`` 必须显式加 ``--allow-motion``，且只发固定步数；
- 不调用 ``calib``、``pump``、``ena`` 等会改变设备状态的 op，也没有刷写代码。

跑法（仓库根目录）：

    python3 eval/m0-real/probe_board.py hello
    python3 eval/m0-real/probe_board.py move --steps 200 --speed 0.05 --allow-motion
    python3 eval/m0-real/probe_board.py watchdog --steps 1600 --speed 0.1 --allow-motion

串口走 ``src/lib/pyshim``（仅标准库 termios），不依赖 pyserial。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import select
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "src", "lib"))

from pyshim.serial import Serial  # noqa: E402

DEFAULT_PORT = "/dev/cu.usbserial-A5069RR4"
DEFAULT_PROTO = 4


def stamp() -> str:
    return _dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]


def log(direction: str, line: str) -> None:
    print(f"{direction} {stamp()} {line}", flush=True)


def send(ser: Serial, payload: dict) -> None:
    line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    log("TX", line)
    ser.write((line + "\n").encode())


def pump(ser: Serial, seconds: float) -> list[dict]:
    """把这段时间收到的行原样打印，并返回其中能解析为 JSON 的对象。"""
    seen: list[dict] = []
    deadline = time.time() + seconds
    while time.time() < deadline:
        ready, _, _ = select.select([ser.fd], [], [], 0.05)
        if not ready:
            continue
        chunk = ser.read(8192)
        if not chunk:
            continue
        for raw in chunk.decode("utf-8", "replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            log("RX", raw)
            try:
                seen.append(json.loads(raw))
            except json.JSONDecodeError:
                pass
    return seen


def heartbeat_loop(ser: Serial, seconds: float) -> None:
    """运动中按 200ms 发 velocity；固件看门狗是 300ms。"""
    end = time.time() + seconds
    seq = 900
    while time.time() < end:
        send(ser, {"id": seq, "op": "velocity", "args": {}})
        seq += 1
        pump(ser, 0.2)


def cmd_hello(ser: Serial, proto: int) -> None:
    send(ser, {"id": 1, "op": "hello", "args": {"proto": proto}})
    pump(ser, 1.0)
    send(ser, {"id": 2, "op": "status", "args": {}})
    pump(ser, 0.5)


def cmd_move(ser: Serial, steps: int, speed: float, proto: int) -> None:
    send(ser, {"id": 1, "op": "hello", "args": {"proto": proto}})
    pump(ser, 1.0)
    send(ser, {"id": 100, "op": "move", "args": {"left": steps, "right": steps, "speed": speed}})
    # eta 由速度与步数决定；多留 1s 收尾（含 ENA 释放）。
    eta = max(0.5, steps / max(200.0, speed * 8000.0)) + 1.0
    deadline = time.time() + eta
    while time.time() < deadline:
        send(ser, {"id": 900, "op": "velocity", "args": {}})
        pump(ser, 0.2)
    send(ser, {"id": 3, "op": "status", "args": {}})
    pump(ser, 0.5)


def cmd_watchdog(ser: Serial, steps: int, speed: float, proto: int) -> None:
    """正常发几条心跳后静默，观察板侧看门狗是否停机。"""
    send(ser, {"id": 1, "op": "hello", "args": {"proto": proto}})
    pump(ser, 1.0)
    send(ser, {"id": 100, "op": "move", "args": {"left": steps, "right": steps, "speed": speed}})
    pump(ser, 0.3)
    heartbeat_loop(ser, 0.6)
    print(f"--- heartbeat silence starts {stamp()} ---", flush=True)
    pump(ser, 1.5)
    send(ser, {"id": 3, "op": "status", "args": {}})
    pump(ser, 0.5)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=["hello", "move", "watchdog"])
    parser.add_argument("--port", default=DEFAULT_PORT)
    parser.add_argument("--proto", type=int, default=DEFAULT_PROTO)
    parser.add_argument("--steps", type=int, default=200)
    parser.add_argument("--speed", type=float, default=0.05)
    parser.add_argument("--allow-motion", action="store_true", help="确认轮子悬空/场地安全，允许发 move")
    args = parser.parse_args()

    if args.command != "hello" and not args.allow_motion:
        parser.error("move/watchdog 会让电机转动；确认现场安全后加 --allow-motion")

    ser = Serial(args.port, 115200, timeout=0.05)
    try:
        ser.reset_input_buffer()
        if args.command == "hello":
            cmd_hello(ser, args.proto)
        elif args.command == "move":
            cmd_move(ser, args.steps, args.speed, args.proto)
        else:
            cmd_watchdog(ser, args.steps, args.speed, args.proto)
    finally:
        ser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
