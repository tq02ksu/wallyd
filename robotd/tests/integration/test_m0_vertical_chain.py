"""GH-90：M0 纵向链的离线（L3 fake transport）证据。

一条链、一个 composition root，把 M0 的各块串起来而不是各测各的：

    本地明确指令 / submitTask(move_distance)
      -> RobotTask + ActionEpisode
      -> RuntimeGuard + base_motion 仲裁
      -> SerialMotion（fake serial transport）-> fake Device
      -> motion.done / motion.aborted
      -> TaskResult（lifecycle / goal_achieved / evidence 分账）

设备侧选 ``ScriptedBoard`` + 真 ``SerialMotion``（不是 fake Motion 端口）：这样
证据覆盖单位换算、串口帧、心跳与板侧事实归属，而不只是 fake 端口的内部记录。
同一时刻只保留一个动作回合，避开 #98 的「晚到事实按最近动作归属」缺陷。

本文件的断言全部是 L3：不驱动电机、不打开真实串口、不测物理位移。
"""

from __future__ import annotations

import socket
import time
from typing import Any, Callable

import pytest

from robotd.api.http import RouteContext, _h_task_cancel, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.core.state import BASE_MOTION
from robotd.safety.causes import StopCause
from tests.helpers import FakeClock, ScriptedBoard
from tests.integration.test_voice_input_boundary import FakeBridge, ManualScheduler


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


def _ctx(app: App, body: dict[str, Any]) -> RouteContext:
    return RouteContext(
        app=app,
        method="POST",
        path="/v1/tasks",
        query={},
        params={},
        body=body,
        handler=_Headers(),  # type: ignore[arg-type]
    )


def _task_ctx(app: App, task_id: str, *, method: str = "GET") -> RouteContext:
    return RouteContext(
        app=app,
        method=method,
        path=f"/v1/tasks/{task_id}",
        query={},
        params={"task_id": task_id},
        body={},
        handler=_Headers(),  # type: ignore[arg-type]
    )


def make_app(
    board: ScriptedBoard | None = None,
    *,
    schedule: ManualScheduler | None = None,
    bridge: FakeBridge | None = None,
) -> tuple[App, ScriptedBoard]:
    board = board or ScriptedBoard()
    app = App(
        # inter_utterance_ms=0：本链只喂合成语音事实，不起真实麦克风，防抖窗口
        # 会把「同一会话里紧接着的下一句」丢掉，与要验证的语义无关。
        Config(sim=False, serial_port="/dev/fake-serial", heartbeat_hz=20.0, inter_utterance_ms=0),
        clock=FakeClock(),
        schedule=schedule,
    )
    app.attach_serial_board(board=board)
    app.start()
    if bridge is not None:
        app.audio.attach(bridge)
    return app, board


def submit_move(app: App, **overrides: Any) -> str:
    body = {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}
    body.update(overrides)
    return _h_task_submit(_ctx(app, body))["task_id"]


def feed(app: App, **event: Any) -> None:
    app.audio.handle_bridge_event(event)


def utterance(app: App, utterance_id: str) -> None:
    feed(app, ev="ready", utterance_id=utterance_id, locale="zh_CN")


def events(app: App, event_type: str) -> list[Any]:
    return [event for event in app.kernel.recent_events(300) if event.type == event_type]


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("等待条件超时")


def motion_ops(board: ScriptedBoard) -> list[str]:
    return [op for op, _args in board.motion_frames()]


def push_motion(board: ScriptedBoard, event: str, **payload: Any) -> None:
    """扮演 FW ``poc-2.2`` 起的板侧：动作事实**带回发起该动作的命令 id**。

    不带 id 的推送只能被「唯一进行中的回合」推断归属，两个回合交错时无法安全
    归属（GH-98）。测试替身必须和真固件一样把 id 带出来。
    """
    board.push(event, {"command_id": board.last_request_id("move"), **payload})


def assert_no_new_motion_frames(board: ScriptedBoard, *, settle: float = 0.2) -> None:
    """心跳是 20 Hz；停止/终态之后静置一个明显长于心跳周期的窗口，帧数必须不变。"""
    before = len(board.motion_frames())
    time.sleep(settle)
    assert len(board.motion_frames()) == before, f"停止/终态后仍有运动帧：{motion_ops(board)}"


# ---------------------------------------------------------------- 判据 1 + 2
def test_submit_task_move_distance_runs_the_whole_chain_without_goal_claim():
    """submitTask(0.3 m, 0.15 m/s) → 任务/回合/仲裁/串口帧/心跳 → motion.done → TaskResult。"""
    app, board = make_app()
    try:
        # --- 受理：HTTP handler 返回 task_id，权威记录与快照一致 ---------------- #
        handle = _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}))
        assert set(handle) == {"task_id"}
        task_id = handle["task_id"]

        public = _h_task_get(_task_ctx(app, task_id))
        assert public["state"] == "running"
        assert public["episode"]["task_id"] == task_id
        assert public["episode"]["action"] == "move_distance"
        assert public["episode"]["outcome"] is None and public["episode"]["finished_at"] is None
        assert "result" not in public

        snapshot = app.snapshot()
        assert snapshot["task_id"] == task_id
        assert snapshot["mode"] == "moving"
        assert snapshot["event_seq"] == app.kernel.last_seq

        # Runtime Guard 的仲裁结果写在权威状态里：base_motion 归这个任务。
        assert app.kernel.read(lambda state: state.resources.get(BASE_MOTION)) == task_id
        assert app.tasks.get(task_id).episode_id == public["episode"]["episode_id"]

        # --- 执行：真 SerialMotion + fake serial transport --------------------- #
        wait_until(lambda: board.op_frames("move"))
        assert board.op_frames("move") == [{"left": 2400, "right": 2400, "speed": 0.15}]
        plan = events(app, "motion.plan")[-1]
        assert plan.payload == {
            "task_id": task_id,
            "episode_id": public["episode"]["episode_id"],
            "left_steps": 2400,
            "right_steps": 2400,
            "eta_ms": 200,
        }
        wait_until(lambda: "velocity" in motion_ops(board))

        # --- 板侧事实：动作回合结束 ≠ 目标达成 -------------------------------- #
        push_motion(board, "board.motion.done", steps=2400)
        wait_until(lambda: _h_task_get(_task_ctx(app, task_id))["state"] == "completed")

        done = _h_task_get(_task_ctx(app, task_id))
        assert done["result"] == {
            "lifecycle": "completed",
            "goal_achieved": None,
            "evidence": "board_reported",
        }
        assert done["episode"]["outcome"] == "completed"
        assert done["episode"]["finished_at"] is not None

        finished = app.snapshot()
        assert finished["mode"] == "idle"
        assert finished["task_id"] is None
        assert finished["event_seq"] == app.kernel.last_seq
        assert app.kernel.read(lambda state: state.resources.get(BASE_MOTION)) is None

        # 终态之后心跳与板侧事实都不能再改写结果或继续落帧。
        assert_no_new_motion_frames(board)
        seq = app.kernel.last_seq
        push_motion(board, "board.motion.done", steps=2400)
        assert app.kernel.last_seq == seq + 1, "晚到事实只进日志"
        assert _h_task_get(_task_ctx(app, task_id)) == done
    finally:
        app.shutdown()


# ---------------------------------------------------------------- 判据 3
def test_invalid_parameters_create_nothing_and_write_no_motion_frames():
    app, board = make_app()
    try:
        before_seq = app.kernel.last_seq
        with pytest.raises(RobotdError) as excinfo:
            submit_move(app, distance_m=0.00001)

        assert excinfo.value.code is ErrorCode.VALIDATION
        assert excinfo.value.details["field"] == "distance_m"
        assert app.tasks.list() == []
        assert app.kernel.last_seq == before_seq
        assert board.motion_frames() == []
        assert app.snapshot()["task_id"] is None
    finally:
        app.shutdown()


def test_no_motion_link_returns_unavailable_and_writes_no_motion_frames():
    """没有 Motion 适配（无串口板）时明确 503/E_UNAVAILABLE，不建任务、不落帧。"""
    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    try:
        app.start()
        assert app.serial_motion is None
        with pytest.raises(RobotdError) as excinfo:
            submit_move(app)
        assert excinfo.value.code is ErrorCode.UNAVAILABLE
        assert excinfo.value.http_status == 503
        assert app.tasks.list() == []
        assert app.kernel.last_seq == 0
    finally:
        app.shutdown()


def test_serial_open_failure_is_visible_and_writes_no_motion_frames():
    """串口打不开：health 明确报原因，能力返回 E_UNAVAILABLE，零任务零帧。"""

    def explode(_port: str, _baud: int, _timeout: float) -> Any:
        raise RobotdError(ErrorCode.UNAVAILABLE, "串口被占用：/dev/fake-serial")

    app = App(Config(sim=False, serial_port="/dev/fake-serial"), clock=FakeClock())
    try:
        app.attach_serial_board(open_fn=explode)
        app.start()
        assert "串口被占用" in (app.health()["device_error"] or "")
        assert app.state.esp32.value == "error"

        with pytest.raises(RobotdError) as excinfo:
            submit_move(app)
        assert excinfo.value.code is ErrorCode.UNAVAILABLE
        assert "串口被占用" in str(excinfo.value.details.get("device_error", ""))
        assert app.tasks.list() == []
        assert app.serial_motion is None
    finally:
        app.shutdown()


def test_serial_write_failure_fails_the_task_with_zero_motion_frames():
    """串口写失败（字节未离开 host）：任务落 FAILED，但一帧运动都没写出。"""
    board = ScriptedBoard(write_error=RobotdError(ErrorCode.LINK, "串口写入失败：broken pipe"))
    app, board = make_app(board)
    try:
        with pytest.raises(RobotdError) as excinfo:
            submit_move(app)
        assert excinfo.value.code is ErrorCode.LINK

        task = app.tasks.list()[0]
        assert task.state.value == "failed"
        assert task.result is not None
        assert task.result.goal_achieved is None
        assert task.result.evidence == "unknown"
        assert task.result.error is not None and task.result.error.code == "E_LINK"
        assert board.motion_frames() == [], "写失败不得留下任何 move/velocity 帧"
        assert app.snapshot()["task_id"] is None
    finally:
        app.shutdown()


def test_move_reply_timeout_never_claims_motion_or_a_goal():
    """已写出但板侧无应答：只有一次 move 尝试、没有心跳，结果 evidence=unknown。

    与「写失败」区别记账：这一次 ``move`` 真的到了板侧，但没有应答就不能宣称
    动作开始，更不能宣称目标达成或物理停止。
    """
    board = ScriptedBoard(move_error=RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时"))
    app, board = make_app(board)
    try:
        with pytest.raises(RobotdError) as excinfo:
            submit_move(app)
        assert excinfo.value.code is ErrorCode.TIMEOUT

        task = app.tasks.list()[0]
        assert task.state.value == "failed"
        assert task.result is not None and task.result.evidence == "unknown"
        assert motion_ops(board) == ["move"]
        time.sleep(0.15)
        assert motion_ops(board) == ["move"], "没有应答就不得开始心跳"
    finally:
        app.shutdown()


# ---------------------------------------------------------------- 判据 4
def test_stop_mid_motion_is_idempotent_and_freezes_motion_frames():
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))

        first = app.safety.request_stop(cause=StopCause.USER_VOICE)
        assert first["stopped"] is True
        assert first["cause"] == "user_voice"
        # 无 request id 的 stop 帧没有可匹配应答：只能报 requested，不能 confirmed。
        assert first["state"] == "requested"
        assert first["board_ack"] is None
        assert board.op_frames("stop") == [{}]

        public = _h_task_get(_task_ctx(app, task_id))
        assert public["state"] == "cancelled"
        assert public["result"] == {
            "lifecycle": "interrupted",
            "goal_achieved": None,
            "evidence": "unknown",
            "reason": "user_voice",
        }
        assert public["episode"]["outcome"] == "interrupted"
        assert app.snapshot()["task_id"] is None
        assert_no_new_motion_frames(board)

        # 幂等：第二次 stop 返回同一种结论，任务终态逐字段不变，帧数不增长。
        frames_at_stop = len(board.motion_frames())
        second = app.safety.request_stop(cause=StopCause.USER_VOICE)
        assert second["state"] == "requested"
        assert second["board_ack"] is None
        assert _h_task_get(_task_ctx(app, task_id)) == public
        assert len(board.motion_frames()) == frames_at_stop

        # 晚到的 motion.done 只进日志，不改终态、不复活动作。
        seq = app.kernel.last_seq
        push_motion(board, "board.motion.done", steps=2400)
        assert app.kernel.last_seq == seq + 1
        assert _h_task_get(_task_ctx(app, task_id)) == public
        assert_no_new_motion_frames(board)
    finally:
        app.shutdown()


# ---------------------------------------------------------------- 判据 5
def test_safety_word_stops_motion_while_speech_final_never_arrives():
    """阻断 speech.final：partial 命中经确认窗口触发 Safety Stop，并冻结运动帧。"""
    schedule = ManualScheduler()
    app, board = make_app(schedule=schedule)
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))

        utterance(app, "utt-m0-stop")
        feed(app, ev="partial", utterance_id="utt-m0-stop", revision=1, text="停")
        assert events(app, "speech.final") == []
        assert events(app, "safety.stop_requested") == []

        schedule.run_next()  # 只推进确认窗口，始终没有 final

        assert events(app, "speech.final") == []
        stop = events(app, "safety.stop_requested")[-1]
        assert stop.payload["cause"] == StopCause.USER_VOICE.value
        assert stop.payload["task_id"] == task_id
        assert events(app, "safety.stopped")

        public = _h_task_get(_task_ctx(app, task_id))
        assert public["state"] == "cancelled"
        assert public["result"]["lifecycle"] == "interrupted"
        assert public["result"]["goal_achieved"] is None
        assert_no_new_motion_frames(board)
    finally:
        app.shutdown()


def test_bridge_safety_word_fact_stops_motion_without_any_asr_text():
    """普通 ASR 整条链路都没有输出时，桥内并行 safety_word 事实仍触发同一停止路径。"""
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))

        feed(app, ev="safety_word", utterance_id="ear-m0-1", text="停")

        assert events(app, "speech.partial") == []
        assert events(app, "speech.final") == []
        assert events(app, "safety.stop_requested")[-1].payload["cause"] == "user_voice"
        public = _h_task_get(_task_ctx(app, task_id))
        assert public["state"] == "cancelled"
        assert public["result"]["lifecycle"] == "interrupted"
        assert_no_new_motion_frames(board)
    finally:
        app.shutdown()


# ---------------------------------------------------------------- 任务取消
def test_task_cancel_mid_motion_is_requested_not_safety_stop_and_freezes_frames():
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))

        cancelled = _h_task_cancel(_task_ctx(app, task_id, method="DELETE"))
        assert cancelled["state"] == "cancelled"
        assert cancelled["result"]["lifecycle"] == "cancelled"
        assert cancelled["result"]["reason"] == "requested"
        assert cancelled["result"]["goal_achieved"] is None
        assert cancelled["episode"]["outcome"] == "cancelled"
        assert board.op_frames("stop") == [{}], "取消运动任务必须联动板侧 stop"
        assert app.snapshot()["task_id"] is None
        assert_no_new_motion_frames(board)

        seq = app.kernel.last_seq
        push_motion(board, "board.motion.done", steps=2400)
        assert app.kernel.last_seq == seq + 1
        assert _h_task_get(_task_ctx(app, task_id)) == cancelled
    finally:
        app.shutdown()


# ---------------------------------------------------------------- motion.aborted
def test_board_abort_motion_fact_ends_the_episode_without_a_goal():
    """板侧 watchdog 的 ``motion.aborted`` 同样只收尾动作回合，不宣称目标达成。"""
    app, board = make_app()
    try:
        task_id = submit_move(app)
        wait_until(lambda: "velocity" in motion_ops(board))

        push_motion(board, "board.motion.aborted", reason="watchdog", hb_age_ms=300)
        wait_until(lambda: _h_task_get(_task_ctx(app, task_id))["state"] == "cancelled")

        public = _h_task_get(_task_ctx(app, task_id))
        assert public["result"] == {
            "lifecycle": "interrupted",
            "goal_achieved": None,
            "evidence": "board_reported",
            "reason": "board_abort",
        }
        assert public["episode"]["outcome"] == "interrupted"
        assert app.snapshot()["task_id"] is None
        assert_no_new_motion_frames(board)
    finally:
        app.shutdown()


# ---------------------------------------------------------------- 证据分账
def _run_terminal_path(path: str) -> dict[str, Any]:
    """跑一条终态路径，返回该任务的公开投影（每条路径一个全新 App）。"""
    if path == "write_failure":
        board: ScriptedBoard = ScriptedBoard(
            write_error=RobotdError(ErrorCode.LINK, "串口写入失败：broken pipe")
        )
        app, board = make_app(board)
    elif path == "move_timeout":
        board = ScriptedBoard(move_error=RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时"))
        app, board = make_app(board)
    else:
        app, board = make_app()
    try:
        if path in {"write_failure", "move_timeout"}:
            with pytest.raises(RobotdError):
                submit_move(app)
            return app.tasks.public_list()[0]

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
            _h_task_cancel(_task_ctx(app, task_id, method="DELETE"))
        else:  # pragma: no cover - 参数错误在调用侧就暴露
            raise AssertionError(f"未知路径 {path}")
        wait_until(lambda: app.tasks.get(task_id).terminal)
        return app.tasks.public(task_id)
    finally:
        app.shutdown()


def test_evidence_ledger_stays_split_across_every_terminal_path():
    """证据分账：lifecycle / goal_achieved / evidence / reason 四列在所有终态上互不冒充。

    这是 M0 最容易「单测各自绿、合起来说谎」的地方：一条链上只要有一处把
    「板侧报告动作结束」写成「目标达成」，或者把「写成功」写成「物理已停」，
    下面的表就会对不上。
    """
    ledger = {
        path: _run_terminal_path(path)["result"]
        for path in (
            "done",
            "stop",
            "safety_word",
            "board_abort",
            "cancel",
            "move_timeout",
            "write_failure",
        )
    }

    assert ledger["done"] == {
        "lifecycle": "completed",
        "goal_achieved": None,
        "evidence": "board_reported",
    }
    assert ledger["stop"] == {
        "lifecycle": "interrupted",
        "goal_achieved": None,
        "evidence": "unknown",
        "reason": "user_voice",
    }
    assert ledger["safety_word"] == ledger["stop"]
    assert ledger["board_abort"] == {
        "lifecycle": "interrupted",
        "goal_achieved": None,
        "evidence": "board_reported",
        "reason": "board_abort",
    }
    assert ledger["cancel"] == {
        "lifecycle": "cancelled",
        "goal_achieved": None,
        "evidence": "unknown",
        "reason": "requested",
    }
    assert ledger["move_timeout"]["lifecycle"] == "failed"
    assert ledger["move_timeout"]["reason"] == "timeout"
    assert ledger["move_timeout"]["error"]["code"] == "E_TIMEOUT"
    assert ledger["write_failure"]["lifecycle"] == "failed"
    assert ledger["write_failure"]["reason"] == "link_lost"
    assert ledger["write_failure"]["error"]["code"] == "E_LINK"

    # 不变量：任何终态都不宣称达成；只有真的收到板侧事实的两条路径可以标
    # ``board_reported``，安全停止 / 取消 / 失败一律 ``unknown``。
    assert all(row["goal_achieved"] is None for row in ledger.values()), ledger
    reported = {p for p, row in ledger.items() if row["evidence"] == "board_reported"}
    assert reported == {"done", "board_abort"}, ledger
    assert all(
        row["evidence"] == "unknown" for path, row in ledger.items() if path not in {"done", "board_abort"}
    ), ledger


# ---------------------------------------------------------------- 判据 6
def test_local_input_stop_task_and_tts_work_without_agentd_or_codex(monkeypatch):
    """不启动 agentd/Codex：本地输入、Stop、任务、TTS 都可用，且 robotd 不外联。

    ``socket.socket.connect`` 被替换成「记录并失败」：任何试图连 agentd/模型服务的
    出站连接都会让本用例失败，而不是静默通过。
    """
    connects: list[Any] = []

    def refuse_connect(self: socket.socket, address: Any) -> None:
        connects.append(address)
        raise AssertionError(f"本地路径不应外联：{address!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse_connect)

    bridge = FakeBridge()
    app, board = make_app(bridge=bridge)
    try:
        # 本地明确指令 → 任务 + 动作回合（不经 agentd）。
        utterance(app, "utt-m0-local")
        feed(app, ev="final", utterance_id="utt-m0-local", text="前进30厘米")

        tasks = app.tasks.list()
        assert len(tasks) == 1
        task_id = tasks[0].task_id
        assert tasks[0].capability == "task_submit"
        assert app.tasks.get(task_id).episode_id == tasks[0].episode_id
        assert app.kernel.read(lambda state: state.episodes[tasks[0].episode_id].action) == "move_distance"
        assert events(app, "cognitive.request") == []
        wait_until(lambda: board.op_frames("move"))
        assert board.op_frames("move") == [{"left": 2400, "right": 2400}]

        # 复杂文本只产生本地 cognitive.request 事件，载荷不含音频/PCM。
        utterance(app, "utt-m0-cognitive")
        feed(app, ev="final", utterance_id="utt-m0-cognitive", text="把桌上的杯子拿过来")
        cognitive = events(app, "cognitive.request")
        assert len(cognitive) == 1
        payload = cognitive[0].payload
        assert set(payload) == {"request_id", "utterance_id", "text", "context"}
        assert payload["context"]["source"] == "voice"
        assert set(payload["context"]) <= {"source", "stop_reason"}
        assert not any("pcm" in key or "audio" in key for key in payload["context"])

        # 本地 Stop：同一 request_stop 路径，任务收尾、帧冻结。
        utterance(app, "utt-m0-local-stop")
        feed(app, ev="final", utterance_id="utt-m0-local-stop", text="停")
        assert app.tasks.get(task_id).state.value == "cancelled"
        assert_no_new_motion_frames(board)

        # TTS：固定模板播报仍交给音频桥（不依赖 agentd/Codex）。放在最后，
        # 因为播报期间的新一轮语音会被打断门控判成 speaking。
        assert app.announce_pause_expired() is True
        assert any(cmd.get("cmd") == "speak" for cmd in bridge.sent)

        types = [event.type for event in app.kernel.recent_events(300)]
        assert not [t for t in types if any(k in t for k in ("pcm", "realtime", "localaudio"))]
        assert connects == [], "robotd 本地路径不得向 agentd/模型服务发起连接"
    finally:
        app.shutdown()


def test_local_move_rejected_by_envelope_stays_silent_and_creates_nothing():
    """已知缺口（记录、不在本票修）：「前进5米」超包线时只有 log.warning。

    本用例钉住的是**不能发生的事**：不建任务、不降级成 CognitiveRequest、零帧。
    不给用户反馈（无事件/无播报）是 #88 评审记录的现状缺口，留给 M1；将来补上
    可观测事实时，这一条需要改成断言那条事实。
    """
    bridge = FakeBridge()
    app, board = make_app(bridge=bridge)
    try:
        utterance(app, "utt-m0-too-far")
        feed(app, ev="final", utterance_id="utt-m0-too-far", text="前进5米")

        assert app.tasks.list() == []
        assert events(app, "cognitive.request") == []
        assert board.motion_frames() == []
        assert events(app, "speech.ignored") == []
    finally:
        app.shutdown()
