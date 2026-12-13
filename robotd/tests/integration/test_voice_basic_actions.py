"""GH-114：robotd 本地语音最小底盘动作面（离线 L2/L3）。

覆盖前进/后退、左转/右转、停止，以及含糊/缺参/超范围不产生动作。全部走
``AudioRuntime`` 的 final 事实 → 本地 typed command → Task Executive，不启动
agentd/Codex、不接真机麦克风。
"""

from __future__ import annotations

import math
from typing import Any, Callable

import pytest

from robotd.app import App
from robotd.config import Config
from robotd.core.types import TaskState
from robotd.safety.causes import StopCause
from tests.helpers import FakeBoard, FakeClock


class ManualScheduler:
    """可控调度器：Safety Word 的确认窗口由测试显式推进。"""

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


def make_app() -> tuple[App, ManualScheduler]:
    scheduler = ManualScheduler()
    app = App(
        Config(sim=True, serial_port="", inter_utterance_ms=0),
        clock=FakeClock(),
        board=FakeBoard(),
        schedule=scheduler,
    )
    app.start()
    return app, scheduler


def utter(app: App, utterance_id: str, text: str) -> None:
    """扮演常驻桥：同一 utterance 的 ready + final 事实。"""
    app.audio.handle_bridge_event({"ev": "ready", "utterance_id": utterance_id, "locale": "zh_CN"})
    app.audio.handle_bridge_event({"ev": "final", "utterance_id": utterance_id, "text": text})


def events(app: App, event_type: str) -> list[Any]:
    return [event for event in app.kernel.recent_events(200) if event.type == event_type]


def episode_action(app: App, task_id: str) -> str:
    task = app.tasks.get(task_id)
    return app.kernel.read(lambda state: state.episodes[task.episode_id].action)


def test_forward_and_backward_map_to_signed_move_distance():
    app, _scheduler = make_app()
    try:
        utter(app, "utt-forward", "往前走 30 厘米")
        forward = app.fake_motion.started[-1]
        assert forward["action"] == "move_distance"
        assert forward["distance_m"] == pytest.approx(0.3)
        first = app.tasks.list()[0]
        assert episode_action(app, first.task_id) == "move_distance"
        app.fake_motion.complete(first.task_id)

        utter(app, "utt-backward", "后退 20 厘米")
        backward = app.fake_motion.started[-1]
        assert backward["action"] == "move_distance"
        assert backward["distance_m"] == pytest.approx(-0.2)
        second = app.tasks.list()[-1]
        app.fake_motion.complete(second.task_id)

        assert app.fake_motion.frame_count() == 2
        started = events(app, "task.started")
        assert {event.payload["task_id"] for event in started} == {first.task_id, second.task_id}
        assert all(event.payload["episode_id"] for event in started)
    finally:
        app.shutdown()


@pytest.mark.parametrize(
    "text,angle_rad,direction",
    [
        ("向左转 90 度", math.pi / 2, "left"),
        ("右转 90 度", -math.pi / 2, "right"),
    ],
)
def test_rotate_becomes_a_typed_rotate_task(text, angle_rad, direction):
    app, _scheduler = make_app()
    try:
        utter(app, "utt-rotate", text)
        tasks = app.tasks.list()
        assert len(tasks) == 1
        task = tasks[0]
        assert episode_action(app, task.task_id) == "rotate"

        record = app.fake_motion.started[-1]
        assert record["action"] == "rotate"
        assert record["angle_rad"] == pytest.approx(angle_rad)
        assert record["direction"] == direction

        started = events(app, "task.started")[-1]
        assert started.payload["task_id"] == task.task_id
        assert started.payload["episode_id"] == task.episode_id

        app.fake_motion.complete(task.task_id)
        done = events(app, "motion.done")[-1]
        assert done.payload["action"] == "rotate"
        assert done.payload["task_id"] == task.task_id
        assert done.payload["episode_id"] == task.episode_id

        finished = app.tasks.get(task.task_id)
        assert finished.state is TaskState.COMPLETED
        assert finished.result is not None
        # 动作结束不是物理到位：motion.done 只能给 board_reported + goal null。
        assert finished.result.goal_achieved is None
        assert finished.result.evidence == "board_reported"
    finally:
        app.shutdown()


@pytest.mark.parametrize("text", ["向右转 200 度", "向左转 0 度", "向前走 2 米", "前进 0 厘米"])
def test_out_of_range_or_zero_is_rejected_without_dispatching(text):
    """清楚但非法的指令不得建任务、落帧，也不得降级成认知请求。"""
    app, _scheduler = make_app()
    try:
        utter(app, "utt-invalid", text)
        assert app.tasks.list() == []
        assert app.fake_motion.frame_count() == 0
        assert events(app, "cognitive.request") == []
        assert events(app, "task.started") == []
    finally:
        app.shutdown()


@pytest.mark.parametrize(
    "text",
    ["向左转", "向右转", "转个弯", "向左转九十度", "前进30度", "左转90厘米", "往左转90度"],
)
def test_ambiguous_or_missing_parameters_do_not_dispatch_an_action(text):
    """含糊/缺参只作为认知请求交给 agentd 澄清，本地不猜动作。"""
    app, _scheduler = make_app()
    try:
        utter(app, "utt-ambiguous", text)
        assert app.tasks.list() == []
        assert app.fake_motion.frame_count() == 0
        cognitive = events(app, "cognitive.request")
        assert len(cognitive) == 1
        assert cognitive[0].payload["text"] == text
    finally:
        app.shutdown()


def test_stop_interrupts_a_running_rotate_on_the_safety_path():
    """停止仍走 Safety Word：不等待 speech.final、不新增普通任务。"""
    app, scheduler = make_app()
    try:
        utter(app, "utt-rotate-run", "向左转90度")
        task = app.tasks.list()[0]
        assert task.state is TaskState.RUNNING

        app.audio.handle_bridge_event({"ev": "ready", "utterance_id": "utt-stop", "locale": "zh_CN"})
        app.audio.handle_bridge_event(
            {"ev": "partial", "utterance_id": "utt-stop", "revision": 1, "text": "停"}
        )
        assert [
            event for event in events(app, "speech.final") if event.payload.get("utterance_id") == "utt-stop"
        ] == []
        scheduler.run_next()

        stop = events(app, "safety.stop_requested")[-1]
        assert stop.payload["cause"] == StopCause.USER_VOICE.value
        finished = app.tasks.get(task.task_id)
        assert finished.state is TaskState.CANCELLED
        assert finished.result is not None and finished.result.lifecycle == "interrupted"
        # 停止不是普通任务，任务表里仍然只有那一条被中断的 rotate。
        assert len(app.tasks.list()) == 1
    finally:
        app.shutdown()
