"""GH-86：submitTask(move_distance) + fake Motion 的最小任务纵向链。

不依赖真实串口/板卡/HTTP socket：直接调用 HTTP handler、Task Executive 与
fake Motion，验证受理、动作事实、终态、反馈与快照来自同一份权威记录。
"""

from __future__ import annotations

from typing import Any, Iterable

import pytest

from robotd.api.http import RouteContext, _h_task_cancel, _h_task_get, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.errors import ErrorCode, RobotdError
from robotd.safety.causes import StopCause
from tests.helpers import FakeBoard, FakeClock


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


def _ctx(app: App, body: dict[str, Any], *, headers: dict[str, str] | None = None) -> RouteContext:
    return RouteContext(
        app=app,
        method="POST",
        path="/v1/tasks",
        query={},
        params={},
        body=body,
        handler=_Headers(headers),  # type: ignore[arg-type]
    )


def _task_ctx(app: App, task_id: str, *, method: str = "GET", body: dict | None = None) -> RouteContext:
    return RouteContext(
        app=app,
        method=method,
        path=f"/v1/tasks/{task_id}",
        query={},
        params={"task_id": task_id},
        body=body or {},
        handler=_Headers(),  # type: ignore[arg-type]
    )


def make_app() -> App:
    app = App(Config(sim=True, serial_port=""), clock=FakeClock(), board=FakeBoard())
    app.start()
    return app


def submit_move(app: App, **overrides: Any) -> str:
    body = {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}
    body.update(overrides)
    return _h_task_submit(_ctx(app, body))["task_id"]


def types(events: Iterable[Any]) -> list[str]:
    return [event.type for event in events]


def test_submit_returns_only_task_id_and_creates_task_plus_episode():
    app = make_app()
    seen: list = []
    app.kernel.subscribe(["task.*"], seen.append)

    handle = _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}))

    assert set(handle) == {"task_id"}
    task_id = handle["task_id"]
    task = app.tasks.get(task_id)
    assert task.state.value == "running"
    assert task.capability == "task_submit"
    assert task.progress == 0.0

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "running"
    assert public["episode"]["task_id"] == task_id
    assert public["episode"]["action"] == "move_distance"
    assert public["episode"]["finished_at"] is None
    assert public["episode"]["outcome"] is None
    assert "result" not in public

    snapshot = app.snapshot()
    assert snapshot["mode"] == "moving"
    assert snapshot["task_id"] == task_id
    assert snapshot["event_seq"] == app.kernel.last_seq

    started = [event for event in seen if event.type == "task.started"]
    assert len(started) == 1
    assert started[0].payload["episode_id"] == public["episode"]["episode_id"]
    assert started[0].payload["state"] == "running"
    assert started[0].payload["progress"] == 0.0

    seen.clear()
    app.tasks.set_progress(task_id, 0.5)
    progress = [event for event in seen if event.type == "task.progress"]
    assert progress[0].payload == {
        "task_id": task_id,
        "episode_id": public["episode"]["episode_id"],
        "state": "running",
        "progress": 0.5,
    }
    app.shutdown()


def test_motion_done_completes_task_without_claiming_goal_achieved():
    app = make_app()
    task_id = submit_move(app)
    ep_id = app.tasks.get(task_id).episode_id
    seen: list = []
    app.kernel.subscribe(["task.*", "motion.*"], seen.append)

    app.fake_motion.complete(task_id)

    task = app.tasks.get(task_id)
    assert task.state.value == "completed"
    assert task.progress == 1.0
    assert task.result is not None
    assert task.result.lifecycle == "completed"
    assert task.result.goal_achieved is None
    assert task.result.goal_achieved is not True
    assert task.result.evidence == "board_reported"

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "completed"
    assert public["episode"]["episode_id"] == ep_id
    assert public["episode"]["outcome"] == "completed"
    assert public["episode"]["finished_at"] is not None
    assert public["result"] == {
        "lifecycle": "completed",
        "goal_achieved": None,
        "evidence": "board_reported",
    }
    assert app.tasks.public_list() == [public]

    snapshot = app.snapshot()
    assert snapshot["mode"] == "idle"
    assert snapshot["task_id"] is None
    assert snapshot["event_seq"] == app.kernel.last_seq

    assert types(seen) == ["motion.done", "task.completed"]
    completed = seen[-1]
    assert completed.payload["episode_id"] == ep_id
    assert completed.payload["state"] == "completed"
    assert completed.payload["progress"] == 1.0
    app.shutdown()


def test_repeated_and_late_motion_events_never_rewrite_terminal_state():
    app = make_app()
    task_id = submit_move(app)
    app.fake_motion.complete(task_id)
    before = _h_task_get(_task_ctx(app, task_id))
    before_seq = app.kernel.last_seq
    seen: list = []
    app.kernel.subscribe(["task.*"], seen.append)

    app.fake_motion.complete(task_id)
    # 重复事实仍会进事件日志（+1），但不得再提交终态事件或改写任务。
    assert app.kernel.last_seq == before_seq + 1
    assert seen == []

    app.fake_motion.abort("fault", task_id=task_id)
    assert app.kernel.last_seq == before_seq + 2
    assert types(seen) == []
    assert _h_task_get(_task_ctx(app, task_id)) == before
    app.shutdown()


def test_cancel_is_terminal_and_late_motion_done_is_ignored():
    app = make_app()
    task_id = submit_move(app)
    seen: list = []
    app.kernel.subscribe(["task.*"], seen.append)

    cancelled = _h_task_cancel(_task_ctx(app, task_id, method="DELETE"))
    assert cancelled["state"] == "cancelled"
    assert cancelled["result"]["lifecycle"] == "cancelled"
    assert cancelled["result"]["reason"] == "requested"
    assert cancelled["result"]["goal_achieved"] is None
    assert cancelled["episode"]["outcome"] == "cancelled"
    seq_after_cancel = app.kernel.last_seq

    app.fake_motion.complete(task_id)

    assert app.kernel.last_seq == seq_after_cancel + 1  # 只多了 motion.done 事实
    after = _h_task_get(_task_ctx(app, task_id))
    assert after == cancelled
    assert types(seen).count("task.cancelled") == 1
    assert "task.completed" not in types(seen)
    app.shutdown()


def test_cancel_after_natural_completion_keeps_the_first_terminal():
    app = make_app()
    task_id = submit_move(app)
    app.fake_motion.complete(task_id)
    completed = _h_task_get(_task_ctx(app, task_id))

    after = _h_task_cancel(_task_ctx(app, task_id, method="DELETE"))

    assert after == completed
    assert after["state"] == "completed"
    assert after["result"]["lifecycle"] == "completed"
    app.shutdown()


def test_motion_aborted_enters_interrupted_terminal_state():
    app = make_app()
    task_id = submit_move(app)

    app.fake_motion.abort("board_abort", evidence="board_reported", task_id=task_id)

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "cancelled"
    assert public["episode"]["outcome"] == "interrupted"
    assert public["result"] == {
        "lifecycle": "interrupted",
        "goal_achieved": None,
        "evidence": "board_reported",
        "reason": "board_abort",
    }
    assert app.snapshot()["task_id"] is None
    app.shutdown()


def test_safety_stop_interrupts_running_move_and_late_facts_are_ignored():
    """安全停止 ≠ 调用方取消：state 仍是 cancelled，lifecycle 与 episode 都是 interrupted。"""
    app = make_app()
    task_id = submit_move(app)

    app.safety.request_stop(cause=StopCause.USER_STOP_API, detail="用户按下停止")

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "cancelled"
    assert public["episode"]["outcome"] == "interrupted"
    assert public["result"] == {
        "lifecycle": "interrupted",
        "goal_achieved": None,
        "evidence": "unknown",
        "reason": "user_stop_api",
    }
    assert app.snapshot()["task_id"] is None

    before_seq = app.kernel.last_seq
    app.fake_motion.complete(task_id)  # 晚到事实只进日志，不得改写已提交终态
    assert app.kernel.last_seq == before_seq + 1
    assert _h_task_get(_task_ctx(app, task_id)) == public
    app.shutdown()


def test_motion_abort_fault_fails_without_fake_success():
    app = make_app()
    task_id = submit_move(app)

    app.fake_motion.abort("fault", task_id=task_id)

    public = _h_task_get(_task_ctx(app, task_id))
    assert public["state"] == "failed"
    assert public["episode"]["outcome"] == "failed"
    assert public["result"]["lifecycle"] == "failed"
    assert public["result"]["goal_achieved"] is None
    assert public["result"]["evidence"] == "unknown"
    assert public["result"]["error"]["code"] == "E_BOARD"
    assert public["result"]["goal_achieved"] is not True
    app.shutdown()


def test_paused_task_is_not_completed_by_motion_done():
    app = make_app()
    task_id = submit_move(app)
    paused = app.tasks.pause(task_id).state.value
    assert paused == "paused"

    app.fake_motion.complete(task_id)
    after = _h_task_get(_task_ctx(app, task_id))
    assert after["state"] == "paused"
    assert after["episode"]["outcome"] is None
    assert "result" not in after

    app.tasks.resume(task_id)
    app.fake_motion.complete(task_id)
    assert _h_task_get(_task_ctx(app, task_id))["state"] == "completed"
    app.shutdown()


def test_idempotency_key_reuses_task_and_rejects_different_parameters():
    app = make_app()
    body = {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}
    headers = {"Idempotency-Key": "move-0001"}
    seen: list = []
    app.kernel.subscribe(["task.*"], seen.append)

    first = _h_task_submit(_ctx(app, body, headers=headers))
    second = _h_task_submit(_ctx(app, body, headers=headers))
    assert first == second
    assert types(seen).count("task.started") == 1
    assert len(app.tasks.list()) == 1

    with pytest.raises(RobotdError) as excinfo:
        _h_task_submit(_ctx(app, {**body, "distance_m": 0.2}, headers=headers))
    assert excinfo.value.code is ErrorCode.STATE
    assert excinfo.value.http_status == 409
    app.shutdown()


def test_without_fake_motion_submit_is_unavailable_and_creates_nothing():
    app = App(Config(sim=False, serial_port="/dev/null"), clock=FakeClock())

    with pytest.raises(RobotdError) as excinfo:
        _h_task_submit(_ctx(app, {"action": "move_distance", "distance_m": 0.3}))

    assert excinfo.value.code is ErrorCode.UNAVAILABLE
    assert app.tasks.list() == []
    assert app.kernel.last_seq == 0
