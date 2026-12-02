#!/usr/bin/env python3
"""GH-90：M0 纵向链离线取证脚本（L3 fake transport，可重跑）。

跑法（仓库根目录，无需 pytest / Node / 真实硬件）：

    python3 eval/m0-vertical-chain/run_m0_chain.py

它走真 ``App`` composition root + 真 ``SerialMotion``，板侧是
``robotd/tests/helpers.py::ScriptedBoard``（fake transport）。每个阶段把可观测量
（串口帧、事件、任务公开投影、快照）原样打印，再按 GH-90 判据 PASS/FAIL。

证据等级：L3。它不驱动电机、不打开真实串口、不测物理位移与停止时延；
真机 L4 只由 #80 / #51 产生。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "robotd" / "src"))
sys.path.insert(0, str(ROOT / "robotd" / "tests"))

from helpers import FakeClock, ScriptedBoard  # noqa: E402
from robotd.api.http import (  # noqa: E402
    RouteContext,
    _h_task_cancel,
    _h_task_get,
    _h_task_submit,
)
from robotd.app import App  # noqa: E402
from robotd.config import Config  # noqa: E402
from robotd.core.errors import ErrorCode, RobotdError  # noqa: E402
from robotd.core.state import BASE_MOTION  # noqa: E402
from robotd.safety.causes import StopCause  # noqa: E402

FAILURES: list[str] = []


class Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


def section(title: str) -> None:
    print()
    print(f"== {title} ==", flush=True)


def dump(label: str, value: Any) -> None:
    print(f"{label}: {json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)}", flush=True)


def check(name: str, ok: bool, detail: Any = None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}", flush=True)
    if not ok:
        FAILURES.append(name)
        if detail is not None:
            dump("    detail", detail)


def ctx(app: App, body: dict[str, Any]) -> RouteContext:
    return RouteContext(
        app=app,
        method="POST",
        path="/v1/tasks",
        query={},
        params={},
        body=body,
        handler=Headers(),  # type: ignore[arg-type]
    )


def task_ctx(app: App, task_id: str, *, method: str = "GET") -> RouteContext:
    return RouteContext(
        app=app,
        method=method,
        path=f"/v1/tasks/{task_id}",
        query={},
        params={"task_id": task_id},
        body={},
        handler=Headers(),  # type: ignore[arg-type]
    )


def make_app(board: ScriptedBoard | None = None) -> tuple[App, ScriptedBoard]:
    board = board or ScriptedBoard()
    app = App(
        Config(sim=False, serial_port="/dev/fake-serial", heartbeat_hz=20.0, inter_utterance_ms=0),
        clock=FakeClock(),
    )
    app.attach_serial_board(board=board)
    app.start()
    return app, board


def submit_move(app: App, **overrides: Any) -> str:
    body = {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}
    body.update(overrides)
    return _h_task_submit(ctx(app, body))["task_id"]


def feed(app: App, **event: Any) -> None:
    app.audio.handle_bridge_event(event)


def utterance(app: App, utterance_id: str) -> None:
    feed(app, ev="ready", utterance_id=utterance_id, locale="zh_CN")


def event_types(app: App) -> list[str]:
    return [event.type for event in app.kernel.recent_events(400)]


def events(app: App, event_type: str) -> list[Any]:
    return [event for event in app.kernel.recent_events(400) if event.type == event_type]


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def motion_ops(board: ScriptedBoard) -> list[str]:
    return [op for op, _args in board.motion_frames()]


def push_motion(board: ScriptedBoard, event: str, **payload: Any) -> None:
    board.push(event, {"command_id": board.last_request_id("move"), **payload})


def frames_frozen(board: ScriptedBoard, *, settle: float = 0.25) -> tuple[bool, int, int]:
    before = len(board.motion_frames())
    time.sleep(settle)
    after = len(board.motion_frames())
    return before == after, before, after


def stop_chain() -> None:
    """判据 1 + 2：submitTask → 任务/回合/仲裁 → 串口帧/心跳 → motion.done → TaskResult。"""
    section("1) submitTask(move_distance, 0.3 m, 0.15 m/s) → motion.done → TaskResult")
    app, board = make_app()
    try:
        handle = _h_task_submit(ctx(app, {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}))
        dump("submit 返回", handle)
        task_id = handle["task_id"]
        public = _h_task_get(task_ctx(app, task_id))
        dump("GET /v1/tasks/{id}", public)
        snap = app.snapshot()
        dump("snapshot", {k: snap[k] for k in ("mode", "task_id", "event_seq", "devices")})

        check("submit 只返回 task_id", set(handle) == {"task_id"}, handle)
        check(
            "任务 running 且回合 action=move_distance",
            public["state"] == "running" and public["episode"]["action"] == "move_distance",
            public,
        )
        check("快照 task_id/mode 与任务一致", snap["task_id"] == task_id and snap["mode"] == "moving", snap)
        check("快照 event_seq 与内核一致", snap["event_seq"] == app.kernel.last_seq)
        owner = app.kernel.read(lambda state: state.resources.get(BASE_MOTION))
        check("base_motion 归当前任务", owner == task_id, owner)

        wait_until(lambda: board.op_frames("move"))
        check(
            "串口写出一次 move（2400 步 @ 8000 steps/m, speed=0.15）",
            board.op_frames("move") == [{"left": 2400, "right": 2400, "speed": 0.15}],
            board.op_frames("move"),
        )
        plan = events(app, "motion.plan")[-1].payload
        dump("motion.plan", plan)
        check("motion.plan 只声明计划步数", plan["left_steps"] == 2400 and plan["right_steps"] == 2400, plan)
        check(
            "运动期有 velocity 心跳", wait_until(lambda: "velocity" in motion_ops(board)), motion_ops(board)
        )

        ena_seq = app.kernel.last_seq
        board.push("board.ena.changed", {"state": "engaged", "why": "motion start"})
        board.push("board.ena.release_scheduled", {"in_ms": 200, "why": "motion stop"})
        wait_until(lambda: len(app.recent_board_facts()) == 2)
        check(
            "板侧 ENA 事实留私有、不增加公开事件序号",
            [fact.type for fact in app.recent_board_facts()]
            == ["board.ena.changed", "board.ena.release_scheduled"]
            and app.kernel.last_seq == ena_seq,
            {"facts": [fact.type for fact in app.recent_board_facts()], "seq": app.kernel.last_seq},
        )

        push_motion(board, "board.motion.done", steps=2400)
        wait_until(lambda: _h_task_get(task_ctx(app, task_id))["state"] == "completed")
        done = _h_task_get(task_ctx(app, task_id))
        dump("GET /v1/tasks/{id} after motion.done", done)
        finished = app.snapshot()
        dump("snapshot after motion.done", {k: finished[k] for k in ("mode", "task_id", "event_seq")})

        check(
            "lifecycle=completed 但 goal_achieved=null, evidence=board_reported",
            done["result"] == {"lifecycle": "completed", "goal_achieved": None, "evidence": "board_reported"},
            done["result"],
        )
        check("ActionEpisode 收尾为 completed", done["episode"]["outcome"] == "completed")
        check(
            "快照回到 idle 且释放 task_id",
            finished["mode"] == "idle" and finished["task_id"] is None,
            finished["mode"],
        )
        frozen, before, after = frames_frozen(board)
        check("终态后不再有运动帧", frozen, {"before": before, "after": after})

        seq = app.kernel.last_seq
        push_motion(board, "board.motion.done", steps=2400)
        late = _h_task_get(task_ctx(app, task_id))
        check(
            "晚到 motion.done 只进日志，不改终态",
            app.kernel.last_seq == seq + 1 and late == done,
            {"seq_before": seq, "seq_after": app.kernel.last_seq},
        )
        dump("task 事件序列", [e.type for e in app.kernel.recent_events(400) if e.type.startswith("task.")])
    finally:
        app.shutdown()


def reject_chain() -> None:
    """判据 3：参数非法 / 无链路 / 串口失败时零运动帧。"""
    section("2) 参数非法、无链路、串口失败 → 零运动帧")
    app, board = make_app()
    try:
        before_seq = app.kernel.last_seq
        try:
            submit_move(app, distance_m=0.00001)
            rejected = None
        except RobotdError as exc:
            rejected = exc
        dump(
            "非法参数错误",
            None
            if rejected is None
            else {
                "code": rejected.code.value,
                "http_status": rejected.http_status,
                "details": dict(rejected.details),
            },
        )
        check(
            "非法参数 → E_VALIDATION",
            rejected is not None and rejected.code is ErrorCode.VALIDATION and rejected.http_status == 400,
        )
        check(
            "非法参数不建任务、不推进 event_seq", app.tasks.list() == [] and app.kernel.last_seq == before_seq
        )
        check("非法参数零运动帧", board.motion_frames() == [], board.motion_frames())
    finally:
        app.shutdown()

    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    try:
        app.start()
        try:
            submit_move(app)
            unavailable = None
        except RobotdError as exc:
            unavailable = exc
        dump(
            "无 Motion 适配错误",
            None
            if unavailable is None
            else {"code": unavailable.code.value, "http_status": unavailable.http_status},
        )
        check(
            "无链路 → E_UNAVAILABLE(503)，不建任务",
            unavailable is not None
            and unavailable.code is ErrorCode.UNAVAILABLE
            and unavailable.http_status == 503
            and app.tasks.list() == [],
        )
    finally:
        app.shutdown()

    board = ScriptedBoard(write_error=RobotdError(ErrorCode.LINK, "串口写入失败：broken pipe"))
    app, board = make_app(board)
    try:
        try:
            submit_move(app)
            write_error = None
        except RobotdError as exc:
            write_error = exc
        task = app.tasks.list()[0]
        dump(
            "串口写失败后的任务",
            {
                "state": task.state.value,
                "result": None if task.result is None else task.result.to_public(),
            },
        )
        check(
            "串口写失败 → E_LINK 且任务失败、无 goal",
            write_error is not None
            and write_error.code is ErrorCode.LINK
            and task.state.value == "failed"
            and task.result is not None
            and task.result.goal_achieved is None
            and task.result.evidence == "unknown",
        )
        check("串口写失败零运动帧", board.motion_frames() == [], board.motion_frames())
    finally:
        app.shutdown()

    board = ScriptedBoard(move_error=RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时"))
    app, board = make_app(board)
    try:
        try:
            submit_move(app)
        except RobotdError:
            pass
        time.sleep(0.15)
        dump("move 已写出但无应答的帧", board.motion_frames())
        check("应答超时：只有一次 move 尝试、没有心跳", motion_ops(board) == ["move"], motion_ops(board))
    finally:
        app.shutdown()


def stop_chain_check() -> None:
    """判据 4：运动中 stop 幂等，停止后无新运动帧。"""
    section("3) 运动中 stop（幂等）→ 帧冻结")
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))
        first = app.safety.request_stop(cause=StopCause.USER_VOICE)
        dump("第一次 stop", first)
        public = _h_task_get(task_ctx(app, task_id))
        dump("任务终态", public)
        check(
            "stop 只报 requested（无匹配应答不称 confirmed）",
            first["state"] == "requested" and first["board_ack"] is None,
            first,
        )
        check("板侧收到一帧 stop", board.op_frames("stop") == [{}], board.op_frames("stop"))
        check(
            "任务 interrupted 且 goal_achieved=null",
            public["state"] == "cancelled"
            and public["result"]["lifecycle"] == "interrupted"
            and public["result"]["goal_achieved"] is None,
            public["result"],
        )
        frozen, before, after = frames_frozen(board)
        check("停止后不再有运动帧", frozen, {"before": before, "after": after})

        frames_at_stop = len(board.motion_frames())
        second = app.safety.request_stop(cause=StopCause.USER_VOICE)
        check(
            "重复 stop 幂等（结论一致、任务不变、帧不增）",
            second["state"] == "requested"
            and second["board_ack"] is None
            and _h_task_get(task_ctx(app, task_id)) == public
            and len(board.motion_frames()) == frames_at_stop,
            {"second": second, "frames": len(board.motion_frames())},
        )
    finally:
        app.shutdown()


def safety_word_chain() -> None:
    """判据 5：阻断 speech.final 时 Safety Word 仍触发 Safety Stop。"""
    section("4) 阻断 speech.final → Safety Word 仍停车")
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))

        utterance(app, "utt-m0-safety")
        feed(app, ev="partial", utterance_id="utt-m0-safety", revision=1, text="停")
        check("partial 命中后、确认窗口前仍未停车", events(app, "safety.stop_requested") == [])
        time.sleep(0.35)  # 默认确认窗口 150 ms；始终没有 final
        dump("speech.final 事件数", len(events(app, "speech.final")))
        check("全程没有 speech.final", events(app, "speech.final") == [])
        stop = events(app, "safety.stop_requested")[-1].payload
        dump("safety.stop_requested", stop)
        check(
            "Safety Word 触发 user_voice 停止",
            stop["cause"] == "user_voice" and stop["task_id"] == task_id,
            stop,
        )
        public = _h_task_get(task_ctx(app, task_id))
        check("任务 interrupted", public["result"]["lifecycle"] == "interrupted", public["result"])
        frozen, before, after = frames_frozen(board)
        check("停车后不再有运动帧", frozen, {"before": before, "after": after})

        # 桥内并行旁路：普通 ASR 一条事实都没有时仍必须停车。
        # 同一 board 已留下上一轮任务的帧，必须确认第二条任务真的重新开始运动，
        # 否则「停车后帧冻结」可能只是在数上一轮留下的帧。
        moves_before = len(board.op_frames("move"))
        heartbeats_before = motion_ops(board).count("velocity")
        task_id2 = submit_move(app)
        check(
            "第二条路径写出新的 move 帧",
            len(board.op_frames("move")) == moves_before + 1,
            board.op_frames("move"),
        )
        check(
            "第二条路径已有新心跳（停车发生在运动中）",
            wait_until(lambda: motion_ops(board).count("velocity") > heartbeats_before),
            motion_ops(board),
        )
        feed(app, ev="safety_word", utterance_id="ear-m0-1", text="停")
        public2 = _h_task_get(task_ctx(app, task_id2))
        dump("桥并行 safety_word 后的任务", {"state": public2["state"], "result": public2["result"]})
        check(
            "桥并行 safety_word 事实同样停车（无 partial/final）",
            public2["state"] == "cancelled" and public2["result"]["lifecycle"] == "interrupted",
            public2["result"],
        )
        frozen, before, after = frames_frozen(board)
        check("第二条停止路径后帧仍冻结", frozen, {"before": before, "after": after})
    finally:
        app.shutdown()


def cancel_chain() -> None:
    section("5) 任务取消（DELETE /v1/tasks/{id}）")
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))
        cancelled = _h_task_cancel(task_ctx(app, task_id, method="DELETE"))
        dump("取消结果", {"state": cancelled["state"], "result": cancelled["result"]})
        check(
            "取消 → cancelled / requested（不是安全停止）",
            cancelled["state"] == "cancelled"
            and cancelled["result"]
            == {
                "lifecycle": "cancelled",
                "goal_achieved": None,
                "evidence": "unknown",
                "reason": "requested",
            },
            cancelled["result"],
        )
        check("取消运动任务联动板侧 stop", board.op_frames("stop") == [{}], board.op_frames("stop"))
        frozen, before, after = frames_frozen(board)
        check("取消后不再有运动帧", frozen, {"before": before, "after": after})
    finally:
        app.shutdown()


def board_abort_chain() -> None:
    section("5b) 板侧 motion.aborted（watchdog）")
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))
        push_motion(board, "board.motion.aborted", reason="watchdog", hb_age_ms=300)
        wait_until(lambda: app.tasks.get(task_id).terminal)
        public = _h_task_get(task_ctx(app, task_id))
        dump("motion.aborted 后的任务", {"state": public["state"], "result": public["result"]})
        check(
            "板侧中止 → interrupted/board_abort，goal_achieved=null，evidence=board_reported",
            public["state"] == "cancelled"
            and public["result"]
            == {
                "lifecycle": "interrupted",
                "goal_achieved": None,
                "evidence": "board_reported",
                "reason": "board_abort",
            },
            public["result"],
        )
        frozen, before, after = frames_frozen(board)
        check("板侧中止后不再有运动帧", frozen, {"before": before, "after": after})
    finally:
        app.shutdown()


def terminal_row(path: str) -> dict[str, Any]:
    """跑一条终态路径，返回 TaskResult 公开投影（每条路径一个全新 App）。"""
    if path == "write_failure":
        app, board = make_app(
            ScriptedBoard(write_error=RobotdError(ErrorCode.LINK, "串口写入失败：broken pipe"))
        )
    elif path == "move_timeout":
        app, board = make_app(ScriptedBoard(move_error=RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时")))
    else:
        app, board = make_app()
    try:
        if path in {"write_failure", "move_timeout"}:
            try:
                submit_move(app)
            except RobotdError:
                pass
            return app.tasks.public_list()[0]["result"]
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))
        if path == "done":
            push_motion(board, "board.motion.done", steps=2400)
        elif path == "stop":
            app.safety.request_stop(cause=StopCause.USER_VOICE)
        elif path == "safety_word":
            feed(app, ev="safety_word", utterance_id="ear-ledger", text="停")
        elif path == "board_abort":
            push_motion(board, "board.motion.aborted", reason="watchdog", hb_age_ms=300)
        elif path == "cancel":
            _h_task_cancel(task_ctx(app, task_id, method="DELETE"))
        wait_until(lambda: app.tasks.get(task_id).terminal)
        return app.tasks.public(task_id)["result"]
    finally:
        app.shutdown()


def ledger_stage() -> None:
    """目标里的「证据分账」：四种终态语义在同一张表上互不冒充。"""
    section("7) 证据分账：lifecycle / goal_achieved / evidence / reason")
    paths = ("done", "stop", "safety_word", "board_abort", "cancel", "move_timeout", "write_failure")
    ledger = {path: terminal_row(path) for path in paths}
    for path, row in ledger.items():
        dump(f"  {path}", row)
    check(
        "任何终态都不宣称 goal_achieved", all(row["goal_achieved"] is None for row in ledger.values()), ledger
    )
    reported = sorted(p for p, row in ledger.items() if row["evidence"] == "board_reported")
    check("只有收到板侧事实的路径标 board_reported", reported == ["board_abort", "done"], reported)
    check(
        "安全停止 / 取消 / 失败一律 evidence=unknown",
        all(row["evidence"] == "unknown" for p, row in ledger.items() if p not in {"done", "board_abort"}),
        ledger,
    )
    check(
        "安全停止与 Safety Word 同为 interrupted/user_voice",
        ledger["stop"] == ledger["safety_word"]
        and ledger["stop"]["lifecycle"] == "interrupted"
        and ledger["stop"]["reason"] == "user_voice",
        ledger["stop"],
    )
    check(
        "调用方取消是 cancelled/requested（不冒充安全停止）",
        ledger["cancel"]["lifecycle"] == "cancelled" and ledger["cancel"]["reason"] == "requested",
        ledger["cancel"],
    )
    check(
        "串口失败按错误码分账（E_TIMEOUT / E_LINK）",
        ledger["move_timeout"]["error"]["code"] == "E_TIMEOUT"
        and ledger["write_failure"]["error"]["code"] == "E_LINK",
        {"timeout": ledger["move_timeout"], "write": ledger["write_failure"]},
    )


def no_agentd_chain() -> None:
    """判据 6：不启动 agentd/Codex，本地输入/Stop/任务/TTS 仍可用，且不外联。"""
    section("6) 关闭 agentd/Codex：本地输入、Stop、任务、TTS")
    import socket

    connects: list[Any] = []
    original_connect = socket.socket.connect

    def refuse_connect(self: socket.socket, address: Any) -> Any:
        connects.append(address)
        raise AssertionError(f"本地路径不应外联：{address!r}")

    class RecordingBridge:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []

        def ready(self) -> bool:
            return True

        def send(self, cmd: dict[str, Any], best_effort: bool = False) -> None:  # noqa: FBT001, FBT002
            self.sent.append(cmd)

    bridge = RecordingBridge()
    app, board = make_app()
    socket.socket.connect = refuse_connect  # type: ignore[method-assign]
    try:
        app.audio.attach(bridge)
        utterance(app, "utt-m0-local")
        feed(app, ev="final", utterance_id="utt-m0-local", text="前进30厘米")
        tasks = app.tasks.list()
        check(
            "本地明确指令建任务（不经 agentd）",
            len(tasks) == 1 and tasks[0].capability == "task_submit" and not events(app, "cognitive.request"),
            [t.task_id for t in tasks],
        )
        task_id = tasks[0].task_id
        wait_until(lambda: board.op_frames("move"))
        check(
            "本地指令下发 move 帧",
            board.op_frames("move") == [{"left": 2400, "right": 2400}],
            board.op_frames("move"),
        )

        utterance(app, "utt-m0-cognitive")
        feed(app, ev="final", utterance_id="utt-m0-cognitive", text="把桌上的杯子拿过来")
        cognitive = events(app, "cognitive.request")
        dump("cognitive.request payload", cognitive[-1].payload)
        check(
            "复杂文本生成本地 cognitive.request（无音频字段）",
            len(cognitive) == 1
            and set(cognitive[0].payload) == {"request_id", "utterance_id", "text", "context"}
            and "pcm" not in json.dumps(cognitive[0].payload, ensure_ascii=False).lower(),
        )
        check(
            "事件流里没有 PCM/realtime/localAudio 类事件",
            not [t for t in event_types(app) if any(k in t for k in ("pcm", "realtime", "localaudio"))],
        )

        utterance(app, "utt-m0-stop")
        feed(app, ev="final", utterance_id="utt-m0-stop", text="停")
        check("本地 Stop 收尾任务", app.tasks.get(task_id).state.value == "cancelled")
        frozen, before, after = frames_frozen(board)
        check("本地 Stop 后帧冻结", frozen, {"before": before, "after": after})

        announced = app.announce_pause_expired()
        dump("TTS 下发", bridge.sent)
        check(
            "TTS 固定模板仍可用", announced is True and any(cmd.get("cmd") == "speak" for cmd in bridge.sent)
        )
        check("robotd 本地路径无任何出站连接", connects == [], connects)
    finally:
        socket.socket.connect = original_connect  # type: ignore[method-assign]
        app.shutdown()


def main() -> int:
    print("GH-90 M0 纵向链离线取证 — L3 fake transport（非 L4，不替代 #80/#51）", flush=True)
    print(f"python: {sys.version.split()[0]}", flush=True)
    stop_chain()
    reject_chain()
    stop_chain_check()
    safety_word_chain()
    cancel_chain()
    board_abort_chain()
    no_agentd_chain()
    ledger_stage()
    print()
    if FAILURES:
        print(f"RESULT: FAIL ({len(FAILURES)} 项)", flush=True)
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("RESULT: PASS — 全部判据在 fake transport 上成立（L3）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
