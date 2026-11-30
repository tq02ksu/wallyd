"""GH-88：robotd 语音输入边界的离线纵向证据。

这里不启动 agentd/Codex，也不使用真实麦克风。``AudioRuntime.handle_bridge_event``
收到的 partial/final 就是桥在同一条处理后音频链上产生的事实；测试用它们证明
Safety Word、本地任务、CognitiveRequest 与 TTS 都不依赖 agentd。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from robotd.app import App
from robotd.config import Config
from robotd.core.types import DeviceStatus, TaskState
from robotd.safety.causes import StopCause
from tests.helpers import FakeBoard, FakeClock


class ManualScheduler:
    def __init__(self) -> None:
        self.pending: list[tuple[int, Callable[[], None]]] = []

    class Handle:
        def __init__(self, scheduler: "ManualScheduler", entry: tuple[int, Callable[[], None]]) -> None:
            self._scheduler = scheduler
            self._entry = entry

        def cancel(self) -> None:
            if self._entry in self._scheduler.pending:
                self._scheduler.pending.remove(self._entry)

    def __call__(self, delay_ms: int, fn: Callable[[], None]) -> "ManualScheduler.Handle":
        entry = (delay_ms, fn)
        self.pending.append(entry)
        return self.Handle(self, entry)

    def run_next(self) -> None:
        assert self.pending, "没有待确认的 Safety Word"
        _delay, fn = self.pending.pop(0)
        fn()


class FakeBridge:
    def __init__(self) -> None:
        self.status = DeviceStatus.READY
        self.sent: list[dict[str, Any]] = []

    def ready(self) -> bool:
        return True

    def send(self, cmd: dict[str, Any], best_effort: bool = False) -> None:  # noqa: FBT001, FBT002
        self.sent.append(cmd)


def make_app(schedule: ManualScheduler | None = None) -> tuple[App, FakeBridge]:
    app = App(
        Config(sim=True, serial_port="", inter_utterance_ms=0),
        clock=FakeClock(),
        board=FakeBoard(),
        schedule=schedule,
    )
    app.start()
    bridge = FakeBridge()
    app.audio.attach(bridge)
    return app, bridge


def feed(app: App, **event: Any) -> None:
    app.audio.handle_bridge_event(event)


def events(app: App, event_type: str) -> list[Any]:
    return [event for event in app.kernel.recent_events(200) if event.type == event_type]


def open_utterance(app: App, utterance_id: str) -> None:
    feed(app, ev="ready", utterance_id=utterance_id, locale="zh_CN")


def test_safety_word_stops_without_any_speech_final():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-safety-no-final")
        feed(app, ev="partial", utterance_id="utt-safety-no-final", revision=1, text="停")

        assert events(app, "speech.final") == []
        assert events(app, "safety.stop_requested") == []

        schedule.run_next()

        assert events(app, "speech.final") == []
        stop = events(app, "safety.stop_requested")[-1]
        assert stop.payload["cause"] == StopCause.USER_VOICE.value
        assert events(app, "safety.stopped")
    finally:
        app.shutdown()


def test_bridge_local_safety_word_event_stops_without_partial_or_final():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-bridge-word")
        feed(app, ev="safety_word", utterance_id="utt-bridge-word", text="停止")

        assert events(app, "speech.partial") == []
        assert events(app, "speech.final") == []
        stop = events(app, "safety.stop_requested")[-1]
        assert stop.payload["cause"] == StopCause.USER_VOICE.value
    finally:
        app.shutdown()


def test_partial_safety_word_and_asr_final_share_utterance_without_duplicate_stop():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-safety-with-final")
        feed(app, ev="partial", utterance_id="utt-safety-with-final", revision=1, text="停")
        schedule.run_next()
        feed(app, ev="final", utterance_id="utt-safety-with-final", text="停")

        finals = events(app, "speech.final")
        assert len(finals) == 1
        assert finals[0].payload["utterance_id"] == "utt-safety-with-final"
        assert len(events(app, "safety.stop_requested")) == 1
        assert events(app, "cognitive.request") == []
    finally:
        app.shutdown()


def test_safety_word_uses_same_boundary_utterance_as_asr_and_creates_no_extra_task():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-same-audio")
        feed(app, ev="partial", utterance_id="utt-same-audio", revision=1, text="前进")
        feed(app, ev="final", utterance_id="utt-same-audio", revision=2, text="前进30厘米")

        tasks = app.tasks.list()
        assert len(tasks) == 1
        assert tasks[0].capability == "task_submit"
        assert app.kernel.read(lambda state: state.episodes[tasks[0].episode_id].action) == "move_distance"
        assert events(app, "safety.stop_requested") == []
        assert events(app, "cognitive.request") == []
    finally:
        app.shutdown()


def test_simple_move_is_local_and_complex_text_only_becomes_cognitive_request():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-local")
        feed(app, ev="final", utterance_id="utt-local", text="前进30厘米")

        tasks = app.tasks.list()
        assert len(tasks) == 1
        assert tasks[0].state is TaskState.RUNNING
        assert events(app, "cognitive.request") == []

        open_utterance(app, "utt-cognitive")
        feed(app, ev="final", utterance_id="utt-cognitive", text="把桌上的杯子拿过来")

        assert len(app.tasks.list()) == 1
        cognitive = events(app, "cognitive.request")
        assert len(cognitive) == 1
        assert cognitive[0].payload["utterance_id"] == "utt-cognitive"
        assert cognitive[0].payload["text"] == "把桌上的杯子拿过来"
        assert cognitive[0].payload["context"]["source"] == "voice"
    finally:
        app.shutdown()


def test_clear_but_invalid_local_move_is_not_reinterpreted_by_agentd():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-invalid-local")
        feed(app, ev="final", utterance_id="utt-invalid-local", text="前进2米")

        assert app.tasks.list() == []
        assert events(app, "cognitive.request") == []
        assert app.fake_motion.frame_count() == 0
    finally:
        app.shutdown()


def test_busy_local_move_is_ignored_locally_not_forwarded_to_agentd():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        app.tasks.submit_move_distance(0.3)
        open_utterance(app, "utt-local-busy")
        feed(app, ev="final", utterance_id="utt-local-busy", text="后退20厘米")

        ignored = events(app, "speech.ignored")
        assert len(ignored) == 1
        assert ignored[0].payload["utterance_id"] == "utt-local-busy"
        assert ignored[0].payload["reason"] == "busy"
        assert len(app.tasks.list()) == 1
        assert events(app, "cognitive.request") == []
    finally:
        app.shutdown()


def test_negation_and_repeat_stop_do_not_create_a_second_cancel_path():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    try:
        app.tasks.submit_move_distance(0.3)
        task_id = app.tasks.list()[0].task_id
        cancelled_before = len(events(app, "task.cancelled"))

        open_utterance(app, "utt-negation")
        feed(app, ev="partial", utterance_id="utt-negation", revision=1, text="停")
        feed(app, ev="partial", utterance_id="utt-negation", revision=2, text="不要停")
        feed(app, ev="final", utterance_id="utt-negation", text="不要停")
        assert events(app, "safety.stop_requested") == []
        assert app.tasks.get(task_id).state is TaskState.RUNNING

        open_utterance(app, "utt-stop-1")
        feed(app, ev="partial", utterance_id="utt-stop-1", revision=1, text="停")
        schedule.run_next()
        feed(app, ev="final", utterance_id="utt-stop-1", text="停")
        open_utterance(app, "utt-stop-2")
        feed(app, ev="final", utterance_id="utt-stop-2", text="停止")

        assert app.tasks.get(task_id).state is TaskState.CANCELLED
        assert len(events(app, "task.cancelled")) == cancelled_before + 1
        assert len(events(app, "safety.stop_requested")) == 2
    finally:
        app.shutdown()


def test_safety_word_respects_a_blocked_first_motion_start_and_writes_zero_frames():
    schedule = ManualScheduler()
    app, _bridge = make_app(schedule)
    entered = threading.Event()
    release = threading.Event()
    original_start = app.fake_motion.start

    def blocking_start(**kwargs: Any) -> None:
        entered.set()
        assert release.wait(5), "测试未放行首次 motion.start"
        original_start(**kwargs)

    app.fake_motion.start = blocking_start  # type: ignore[method-assign]
    submit_error: list[BaseException] = []

    def submit() -> None:
        try:
            app.tasks.submit_move_distance(0.3)
        except BaseException as exc:  # noqa: BLE001 - 线程里的失败带回主线程断言
            submit_error.append(exc)

    worker = threading.Thread(target=submit, daemon=True)
    try:
        worker.start()
        assert entered.wait(3), "任务没有被受理到首次 motion.start"
        task = app.tasks.list()[0]
        assert task.state is TaskState.RUNNING

        open_utterance(app, "utt-blocked-start")
        feed(app, ev="partial", utterance_id="utt-blocked-start", revision=1, text="停")
        schedule.run_next()

        assert app.tasks.get(task.task_id).state is TaskState.CANCELLED
        assert app.tasks.get(task.task_id).result is not None
        assert app.tasks.get(task.task_id).result.lifecycle == "interrupted"
        assert events(app, "safety.stop_requested")[-1].payload["task_id"] == task.task_id
    finally:
        release.set()
        worker.join(5)
        assert not worker.is_alive()
        assert submit_error == []
        assert app.fake_motion.frame_count() == 0
        app.shutdown()


def test_local_input_stop_task_and_tts_work_without_agentd_or_codex():
    schedule = ManualScheduler()
    app, bridge = make_app(schedule)
    try:
        open_utterance(app, "utt-no-agentd")
        feed(app, ev="final", utterance_id="utt-no-agentd", text="后退20厘米")
        task = app.tasks.list()[0]
        assert task.state is TaskState.RUNNING

        open_utterance(app, "utt-no-agentd-stop")
        feed(app, ev="final", utterance_id="utt-no-agentd-stop", text="停")
        assert app.tasks.get(task.task_id).state is TaskState.CANCELLED

        assert app.announce_pause_expired() is True
        assert any(cmd.get("cmd") == "speak" for cmd in bridge.sent)
    finally:
        app.shutdown()
