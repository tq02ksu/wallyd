"""GH-86 运行时 payload 门禁：真实路径发出的事件必须落在 contracts/events.json 里。

``check.mjs`` / ``task-contract.test.mjs`` 证明契约本身自洽；本文件证明 robotd
在**实际路径**上发出的事件没有越出契约枚举。评审退回的核心缺口是：

- 安全停止把内部 cause ``user_stop_api`` 直接写进 ``task.cancelled.reason``；
- 音频失败把 ``engine_error`` / ``bridge_exit`` / ``audio_unavailable`` 写进
  ``task.failed.reason``；

这些都不是 ``task.*`` 事件的合法稳定码。内部原因必须映射后再发出，原始原因
只保留在 ``TaskResult.reason`` / ``ActionEpisode.reason``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

import pytest

from robotd.api.http import RouteContext, _h_stop, _h_task_cancel, _h_task_submit
from robotd.app import App
from robotd.config import Config
from robotd.core.types import Exclusivity
from robotd.safety.causes import StopCause
from tests.helpers import FakeBoard, FakeClock

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


class _Headers:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = dict(headers or {})


class FakeScheduler:
    """可控调度器：不真等暂停上限，测试里显式触发到期回调。"""

    def __init__(self) -> None:
        self.scheduled: list[tuple[int, Any]] = []

    def __call__(self, delay_ms: int, fn: Any) -> Any:
        timer = _FakeTimer()
        self.scheduled.append((delay_ms, fn))
        return timer

    def fire_all(self) -> None:
        for _, fn in list(self.scheduled):
            fn()


class _FakeTimer:
    def cancel(self) -> None:
        return None


def payload_specs() -> dict[str, dict[str, Any]]:
    source = json.loads((CONTRACTS / "events.json").read_text(encoding="utf-8"))
    return {event["type"]: event["payload"] for event in source["events"]}


_TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
}


def payload_problems(spec: dict[str, Any], payload: dict[str, Any]) -> list[str]:
    """按 events.json 的 payload 定义校验：未声明字段、缺失必填、类型与枚举。"""
    problems: list[str] = []
    for key in payload:
        if key not in spec:
            problems.append(f"未声明字段 {key}")
    for field, definition in spec.items():
        value = payload.get(field)
        if value is None:
            if definition.get("required") is True:
                problems.append(f"{field} 必填但缺失")
            continue
        check = _TYPE_CHECKS.get(definition.get("type"))
        if check is not None and not check(value):
            problems.append(f"{field} 必须是 {definition['type']}")
        allowed = definition.get("enum")
        if isinstance(allowed, list) and value not in allowed:
            problems.append(f"{field}={value!r} 不在枚举 {allowed!r}")
    return problems


def assert_payloads_legal(events: Iterable[Any], *types: str) -> None:
    specs = payload_specs()
    checked = 0
    for event in events:
        if types and event.type not in types:
            continue
        assert event.type in specs, f"{event.type} 未登记"
        problems = payload_problems(specs[event.type], dict(event.payload))
        assert problems == [], f"{event.type} payload 违约：{problems}：{dict(event.payload)}"
        checked += 1
    assert checked > 0, f"没有收集到 {types or '任务'} 事件，断言会空转"


def make_app(*, scheduler: FakeScheduler | None = None) -> App:
    app = App(
        Config(sim=True, serial_port=""),
        clock=FakeClock(),
        board=FakeBoard(),
        schedule=scheduler or FakeScheduler(),
    )
    app.start()
    return app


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


def _task_ctx(app: App, task_id: str, *, method: str = "DELETE") -> RouteContext:
    return RouteContext(
        app=app,
        method=method,
        path=f"/v1/tasks/{task_id}",
        query={},
        params={"task_id": task_id},
        body={},
        handler=_Headers(),  # type: ignore[arg-type]
    )


def _stop_ctx(app: App, body: dict[str, Any]) -> RouteContext:
    return RouteContext(
        app=app,
        method="POST",
        path="/v1/robot/stop",
        query={},
        params={},
        body=body,
        handler=_Headers(),  # type: ignore[arg-type]
    )


def submit_move(app: App) -> str:
    body = {"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15}
    return _h_task_submit(_ctx(app, body))["task_id"]


def collect(app: App) -> list:
    events: list = []
    app.kernel.subscribe(["task.*", "safety.*", "motion.*"], events.append)
    return events


def test_user_cancel_emits_contract_legal_task_and_safety_payloads():
    app = make_app()
    task_id = submit_move(app)
    episode_id = app.tasks.get(task_id).episode_id
    events = collect(app)

    body = _h_task_cancel(_task_ctx(app, task_id))

    assert body["state"] == "cancelled"
    assert body["result"]["lifecycle"] == "cancelled"
    assert body["result"]["reason"] == "requested"
    cancelled = [e for e in events if e.type == "task.cancelled"]
    assert len(cancelled) == 1
    assert cancelled[0].payload["reason"] == "requested"
    assert_payloads_legal(events, "task.cancelled", "safety.stopped", "safety.stop_requested")
    for event in events:
        if event.type.startswith("safety."):
            assert event.payload["task_id"] == task_id
            assert event.payload["episode_id"] == episode_id
    app.shutdown()


@pytest.mark.parametrize("cause", list(StopCause))
def test_safety_stop_emits_contract_legal_payloads(cause: StopCause):
    app = make_app()
    task_id = submit_move(app)
    episode_id = app.tasks.get(task_id).episode_id
    events = collect(app)

    # 走真实停止入口（POST /v1/robot/stop 的 handler），不是直接调内部方法。
    _h_stop(_stop_ctx(app, {"cause": cause.value, "detail": f"测试停止 {cause.value}"}))

    task = app.tasks.get(task_id)
    assert task.state.value == "cancelled"
    assert task.result is not None
    # 安全停止是「打断」，不是调用方取消：state 仍是 cancelled，lifecycle 是 interrupted。
    assert task.result.lifecycle == "interrupted"
    # 原始原因保留在 TaskResult，事件里是稳定码。
    assert task.result.reason == cause.value
    cancelled = [e for e in events if e.type == "task.cancelled"]
    assert len(cancelled) == 1
    assert cancelled[0].payload["reason"] == "stop"
    assert_payloads_legal(events, "task.cancelled", "safety.stopped", "safety.stop_requested")
    for event in events:
        if event.type.startswith("safety."):
            assert event.payload["task_id"] == task_id
            assert event.payload["episode_id"] == episode_id
    app.shutdown()


def test_pause_timeout_emits_contract_legal_payloads():
    scheduler = FakeScheduler()
    app = make_app(scheduler=scheduler)
    task_id = submit_move(app)
    app.tasks.pause(task_id)
    events = collect(app)

    scheduler.fire_all()

    task = app.tasks.get(task_id)
    assert task.state.value == "cancelled"
    assert task.result is not None
    assert task.result.lifecycle == "cancelled"
    cancelled = [e for e in events if e.type == "task.cancelled"]
    assert len(cancelled) == 1
    assert cancelled[0].payload["reason"] == "pause_timeout"
    assert_payloads_legal(events, "task.pause_expired", "task.cancelled")
    app.shutdown()


def test_audio_failure_paths_emit_contract_legal_payloads():
    app = make_app()
    events = collect(app)

    # 受理后音频动作没能开始（handler 在异常时调用 audio_unavailable）。
    listen = app.tasks.submit("speech.listen", Exclusivity.SOFT)
    app.tasks.audio_unavailable(listen.task_id, RuntimeError("bridge down"))
    # 一轮「听」以引擎错误结束。
    heard = app.tasks.submit("speech.listen", Exclusivity.SOFT)
    app.tasks.utterance_finished(heard.task_id, "failed", "engine_error")
    # 播报被桥退出打断。
    spoke = app.tasks.submit("robot.announce", Exclusivity.SOFT)
    app.tasks.response_finished(spoke.task_id, "cancelled")

    failed = [e for e in events if e.type == "task.failed"]
    assert {e.payload["reason"] for e in failed} == {"internal"}
    assert all(e.payload["error"]["code"] == "E_UNAVAILABLE" for e in failed)

    cancelled = [e for e in events if e.type == "task.cancelled"]
    assert [e.payload["reason"] for e in cancelled] == ["preempted"]
    assert_payloads_legal(events, "task.failed", "task.cancelled")

    # 原始原因保留在 TaskResult，不被映射覆盖。
    assert app.tasks.get(listen.task_id).result.reason == "audio_unavailable"
    assert app.tasks.get(heard.task_id).result.reason == "engine_error"
    assert app.tasks.get(spoke.task_id).result.reason == "interrupted"
    app.shutdown()


def test_motion_facts_emit_contract_legal_task_payloads():
    app = make_app()
    done_id = submit_move(app)
    events = collect(app)

    app.fake_motion.complete(done_id)
    aborted_id = submit_move(app)
    app.fake_motion.abort("timeout", task_id=aborted_id)

    assert_payloads_legal(
        events,
        "motion.done",
        "motion.aborted",
        "task.completed",
        "task.failed",
    )
    failed = [e for e in events if e.type == "task.failed"]
    assert [e.payload["reason"] for e in failed] == ["timeout"]
    app.shutdown()


def test_full_lifecycle_payloads_project_task_feedback():
    """task.* 的每个状态事件都必须能投影成 TaskFeedback（含 episode_id）。"""
    app = make_app()
    events = collect(app)

    task_id = submit_move(app)
    app.tasks.set_progress(task_id, 0.4)
    app.tasks.pause(task_id)
    app.tasks.resume(task_id)
    app.fake_motion.complete(task_id)

    assert_payloads_legal(
        events,
        "task.started",
        "task.progress",
        "task.paused",
        "task.resumed",
        "task.completed",
        "safety.stopped",
    )
    task_events = [e for e in events if e.type.startswith("task.")]
    assert len(task_events) == 5
    for event in task_events:
        assert {"task_id", "episode_id", "state", "progress"} <= set(event.payload), event.type
        assert event.payload["task_id"] == task_id

    # 暂停触发的 safety.stopped 也必须能关联回同一动作回合。
    paused_stop = [e for e in events if e.type == "safety.stopped" and e.payload["reason"] == "task_pause"]
    assert len(paused_stop) == 1
    assert paused_stop[0].payload["episode_id"] == app.tasks.get(task_id).episode_id
    app.shutdown()
