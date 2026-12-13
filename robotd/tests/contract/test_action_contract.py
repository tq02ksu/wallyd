"""GH-85 契约门禁：submitTask(move_distance)、ActionEpisode、TaskResult。

读的是 ``contracts/generated/*.json``（已由 ``npm run contract:check`` 证明与源一致），
所以本测试不依赖 PyYAML，也不在 CI 里跑 Node。

Node 侧 ``contracts/tools/task-contract.test.mjs`` 用 openapi-backend 校验实例；
这里补「Python 实现 == 契约」：路由/能力/未实现语义，以及两侧都读同一份策略。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from robotd.api.http import RouteContext, _h_task_submit, build_routes
from robotd.capabilities import Implementation, Registry
from robotd.core.errors import ErrorCode, RobotdError
from robotd.core.types import TaskState
from robotd.task import executive as task_executive

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def load(name: str) -> dict:
    path = CONTRACTS / "generated" / name
    assert path.exists(), f"缺生成物 {path}；先跑 npm run contract:generate"
    return json.loads(path.read_text(encoding="utf-8"))


def load_source() -> dict:
    return json.loads((CONTRACTS / "events.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def spec() -> dict:
    return load("openapi.json")


@pytest.fixture(scope="module")
def events() -> dict:
    return load("robotd-events.json")


@pytest.fixture(scope="module")
def tools() -> list[dict]:
    return load("mcp-tools.json")


def schema_of(spec: dict, node: dict) -> dict:
    ref = node.get("$ref")
    if ref:
        return spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]
    return node


class _FakeApp:
    def __init__(self) -> None:
        self.registry = Registry()
        self.tasks = _StubTasks()
        self.fake_motion = _StubMotion()


class _StubTask:
    task_id = "t-0001"
    episode_id = "e-t-0001"
    state = TaskState.RUNNING


class _StubTasks:
    def __init__(self) -> None:
        self.calls: list[tuple[float, float | None, str | None]] = []

    def submit_move_distance(
        self,
        distance_m: float,
        speed_mps: float | None,
        *,
        idempotency_key: str | None = None,
    ) -> _StubTask:
        self.calls.append((distance_m, speed_mps, idempotency_key))
        return _StubTask()


class _StubMotion:
    def __init__(self) -> None:
        self.started: list[dict] = []

    def start(self, **kwargs) -> None:
        self.started.append(kwargs)


def _ctx(body: dict) -> RouteContext:
    return RouteContext(
        app=_FakeApp(),  # type: ignore[arg-type]
        method="POST",
        path="/v1/tasks",
        query={},
        params={},
        body=body,
        handler=None,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------- 操作面
def test_submit_operation_is_declared_and_curated(spec):
    operation = spec["paths"]["/v1/tasks"]["post"]
    assert operation["operationId"] == "task_submit"
    # 实现前不进 Codex 工具面：契约必须显式排除，而不是靠调用方自觉。
    assert operation.get("x-mcp-exclude") is True
    assert operation.get("x-requires-approval") in (None, False)
    body_ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert body_ref.endswith("/TaskSubmitRequest")
    ok_ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ok_ref.endswith("/TaskHandle")


def test_move_distance_requires_si_units(spec):
    request = spec["components"]["schemas"]["TaskSubmitRequest"]
    variants = request["oneOf"]
    assert len(variants) == 1
    move = schema_of(spec, variants[0])
    assert move["additionalProperties"] is False
    assert {"action", "distance_m"} <= set(move["required"])
    assert "distance" not in move["properties"], "不得声明无单位的 distance"
    distance = move["properties"]["distance_m"]
    speed = move["properties"]["speed_mps"]
    assert distance["x-unit"] == "m"
    assert speed["x-unit"] == "m/s"
    assert move["x-units"] == {"distance_m": "m", "speed_mps": "m/s"}
    assert distance["x-nonzero"] is True
    # review on #85：没有一手依据的量程/缺省速度不得冻结；留给 #87 Runtime Guard。
    for key in ("minimum", "maximum", "x-min-abs", "default"):
        assert key not in distance, f"distance_m 不得声明没有一手依据的 {key}"
    for key in ("maximum", "default", "exclusiveMinimum", "exclusiveMaximum"):
        assert key not in speed, f"speed_mps 不得声明没有一手依据的 {key}"
    # OAS 3.0 的 exclusiveMinimum 只能是布尔且必须与 minimum 成对；数值写法不是有效
    # 3.0，布尔写法又会让本仓库的 draft-07 meta-schema 判文档无效。严格 >0 用扩展
    # x-positive 声明，由 handler（下方参数负例）与契约测试执行。
    assert speed["x-positive"] is True
    assert speed["minimum"] == 0
    # speed_mps 可省略；缺省值尚未定案，必须显式交给 #87，而不是让实现各自决定。
    assert move["x-default-policy"] == {"speed_mps": "deferred_to_runtime_guard"}
    assert move["properties"]["action"]["enum"] == ["move_distance"]


_SUBSCHEMA_SINGLE = ("items", "additionalProperties", "additionalItems", "not")
_SUBSCHEMA_LIST = ("allOf", "anyOf", "oneOf")
_SUBSCHEMA_MAP = ("properties", "patternProperties")


def _walk_schema(node: object, path: str, problems: list[str]) -> None:
    """按 OAS 3.0/draft-04 检查排他上下界；与 contracts/tools/oas30.mjs 同规则。"""
    if not isinstance(node, dict):
        return
    for key, pair in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
        if key not in node:
            continue
        value = node[key]
        if not isinstance(value, bool):
            problems.append(f"{path}/{key} 必须是 boolean（OAS 3.0/draft-04），实际 {value!r}")
        elif isinstance(node.get(pair), bool) or not isinstance(node.get(pair), (int, float)):
            problems.append(f"{path}/{key} 需要同时声明数值型 {pair}")
    for key in _SUBSCHEMA_SINGLE:
        _walk_schema(node.get(key), f"{path}/{key}", problems)
    for key in _SUBSCHEMA_LIST:
        for i, sub in enumerate(node.get(key) or []):
            _walk_schema(sub, f"{path}/{key}[{i}]", problems)
    for key in _SUBSCHEMA_MAP:
        for name, sub in (node.get(key) or {}).items():
            _walk_schema(sub, f"{path}/{key}/{name}", problems)


def _schema_roots(doc: dict) -> list[tuple[str, dict]]:
    roots: list[tuple[str, dict]] = []

    def collect(node: object, path: str) -> None:
        if isinstance(node, list):
            for i, sub in enumerate(node):
                collect(sub, f"{path}[{i}]")
            return
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            if key == "schema" and isinstance(value, dict):
                roots.append((f"{path}/{key}", value))
            elif key == "schemas" and path.endswith("/components"):
                for name, sub in (value or {}).items():
                    roots.append((f"{path}/{key}/{name}", sub))
            collect(value, f"{path}/{key}")

    collect(doc, "#")
    return roots


def test_oas30_exclusive_bounds_are_compliant(spec):
    """数值型 exclusiveMinimum 能通过 openapi-backend 的 draft-07 meta-schema，
    却不是有效 OAS 3.0；独立门禁拒绝它，CalibrationUpdate 也没有例外。"""
    assert re.match(r"^3\.0\.\d+$", spec["openapi"]), spec["openapi"]
    problems: list[str] = []
    for path, root in _schema_roots(spec):
        _walk_schema(root, path, problems)
    assert problems == [], problems
    calib = spec["components"]["schemas"]["CalibrationUpdate"]["properties"]
    for field in ("steps_per_m", "wheelbase_mm"):
        assert "exclusiveMinimum" not in calib[field]
        assert calib[field]["x-positive"] is True
        assert calib[field]["minimum"] == 0


def test_task_handle_is_only_a_reference(spec):
    handle = spec["components"]["schemas"]["TaskHandle"]
    assert handle["additionalProperties"] is False
    assert set(handle["required"]) == {"task_id"}
    assert set(handle["properties"]) == {"task_id"}
    # 引用不能携带终态结论；Task 投影才有可选的 episode/result。
    task = spec["components"]["schemas"]["Task"]
    assert "episode" in task["properties"]
    assert "result" in task["properties"]


def test_task_feedback_projects_lifecycle_not_result(spec):
    """TaskFeedback 只报状态/进度；达成结论与证据等级只在 TaskResult。"""
    feedback = spec["components"]["schemas"]["TaskFeedback"]
    assert feedback["additionalProperties"] is False
    # GH-86：受理即创建 ActionEpisode，反馈必须能关联回动作回合。
    assert set(feedback["required"]) == {"task_id", "episode_id", "state", "progress"}
    assert "暂未产生" not in feedback["properties"]["episode_id"]["description"]
    for banned in ("goal_achieved", "evidence", "lifecycle", "result"):
        assert banned not in feedback["properties"]
    assert feedback["properties"]["state"]["$ref"].endswith("/TaskState")


def test_action_episode_can_be_open_or_closed(spec):
    """ActionEpisode 的 open 状态必须可表达；它不是 TaskResult 的别名。"""
    episode = spec["components"]["schemas"]["ActionEpisode"]
    assert episode["additionalProperties"] is False
    assert {"episode_id", "task_id", "action", "started_at"} <= set(episode["required"])
    assert "goal_achieved" not in episode["properties"]
    assert episode["properties"]["finished_at"]["nullable"] is True
    outcome = episode["properties"]["outcome"]
    assert outcome["nullable"] is True
    # null 必须显式在 enum 里：OAS 3.0 的 nullable 不会自动扩展 enum。
    assert outcome["enum"] == ["completed", "failed", "cancelled", "interrupted", None]


def test_task_result_separates_lifecycle_goal_and_evidence(spec):
    result = spec["components"]["schemas"]["TaskResult"]
    assert {"lifecycle", "goal_achieved", "evidence"} <= set(result["required"])
    assert schema_of(spec, result["properties"]["lifecycle"])["enum"] == [
        "completed",
        "failed",
        "cancelled",
        "interrupted",
    ]
    evidence = schema_of(spec, result["properties"]["evidence"])["enum"]
    assert evidence == ["unknown", "board_reported", "sensor_verified"]
    goal = result["properties"]["goal_achieved"]
    assert goal["type"] == "boolean" and goal["nullable"] is True

    policy = result["x-task-result-policy"]
    assert policy["invariants"] == [
        "non_null_goal_achieved_requires_sensor_verified",
        "non_completed_lifecycle_requires_goal_achieved_null",
        "board_reported_is_not_goal_achieved",
    ]
    assert policy["goal_achieved_non_null_requires"]["evidence"] == "sensor_verified"
    assert policy["goal_achieved_must_be_null_for"] == ["failed", "cancelled", "interrupted"]
    assert policy["evidence_order"] == ["unknown", "board_reported", "sensor_verified"]
    assert policy["motion_done_implies"] == {
        "applies_when_state_in": ["running"],
        "lifecycle": "completed",
        "goal_achieved": None,
        "evidence": "board_reported",
    }
    assert policy["terminal_arbitration"] == {
        "rule": "first_terminal_wins",
        "terminal_states": ["completed", "failed", "cancelled"],
        "late_motion_done": "ignored",
        "late_motion_aborted": "ignored",
    }


def test_motion_done_cannot_imply_goal_achieved(events):
    registered = {event["type"]: event for event in events["events"]}
    done = registered["motion.done"]
    assert "goal_achieved" not in done["payload_fields"]
    assert {"task_id", "episode_id", "action", "evidence"} <= set(done["required_fields"])
    source = next(e for e in load_source()["events"] if e["type"] == "motion.done")
    assert source["payload"]["evidence"]["enum"] == ["board_reported"]
    assert "goal_achieved" not in source["payload"]

    aborted = next(e for e in load_source()["events"] if e["type"] == "motion.aborted")
    assert "goal_achieved" not in aborted["payload"]
    assert "sensor_verified" not in aborted["payload"]["evidence"]["enum"]


def test_motion_fact_action_enum_covers_the_typed_rotate_action(events):
    """GH-114：motion.done / motion.aborted 的 action 是 typed 动作名，旋转也走同一契约。

    反向判据：从 events.json 去掉 ``rotate`` 后本断言直接变红；SerialMotion /
    FakeMotion 发出的 rotate 事实也会被 runtime payload 门禁拒绝。
    """
    source = {event["type"]: event for event in load_source()["events"]}
    for name in ("motion.done", "motion.aborted"):
        assert source[name]["payload"]["action"]["enum"] == ["move_distance", "rotate"], name
        assert "action" in {event["type"]: event for event in events["events"]}[name]["required_fields"]


def test_task_events_never_carry_goal_achieved(events):
    for event in events["events"]:
        if event["type"].startswith("task."):
            assert "goal_achieved" not in event["payload_fields"], event["type"]


def test_task_events_project_episode_state_and_progress(events):
    """GH-86：task.* 事件必须能投影成 TaskFeedback（episode_id/state/progress）。"""
    registered = {event["type"]: event for event in events["events"]}
    for name in (
        "task.started",
        "task.progress",
        "task.completed",
        "task.failed",
        "task.cancelled",
        "task.paused",
        "task.resumed",
        "task.pause_expired",
    ):
        assert {"episode_id", "state", "progress"} <= set(registered[name]["required_fields"]), name


def test_stop_confirmation_is_machine_readable(events):
    stop = events["stop_confirmation"]
    assert stop["states"] == ["requested", "confirmed", "unknown"]
    assert stop["confirmed_requires"] == "board_stop_reply_with_matching_request_id"
    assert stop["write_success_is"] == "requested"
    assert stop["unaddressed_stop"]["request_has_id"] is False
    assert stop["unaddressed_stop"]["max_state"] == "unknown"
    assert "confirmed" not in stop["unaddressed_stop"]["allowed_states"]

    requested = next(e for e in events["events"] if e["type"] == "safety.stop_requested")
    source_requested = next(e for e in load_source()["events"] if e["type"] == "safety.stop_requested")
    assert stop["states"] == source_requested["payload"]["state"]["enum"]
    # 关联字段必须登记，否则安全停止无法回到 ActionEpisode 时间线。
    assert "episode_id" in requested["payload_fields"]


# ---------------------------------------------------------------- 实现侧
def test_task_submit_route_is_implemented_for_fake_motion(spec):
    routes = {route.operation_id: route for route in build_routes(debug=False)}
    route = routes["task_submit"]
    assert (route.method, route.template) == ("POST", "/v1/tasks")
    assert route.requires_approval is False

    capability = Registry().by_public_name("task_submit")
    assert capability.implementation is Implementation.IMPLEMENTED
    assert capability.mcp_exclude is True
    assert capability.requires_approval is False

    operation = spec["paths"]["/v1/tasks"]["post"]
    assert operation["operationId"] == route.operation_id
    # 契约描述必须与实现状态一致：GH-86 fake Motion 与 GH-89 串口 Device Adapter
    # 都返回 200；没有 Motion 端口/链路未就绪才是 503。
    description = operation["description"]
    assert "GH-89" in description
    assert "串口 Device Adapter" in description
    assert "已实现" in description
    assert "503/E_UNAVAILABLE" in description
    assert "契约先行，路由已声明但能力未实现" not in description


def test_task_result_policy_maps_reasons_to_lifecycle_and_event_codes(spec, events):
    """GH-86 评审：cancelled 的 interrupted 例外与 task.* reason 映射必须机器可读。"""
    result = spec["components"]["schemas"]["TaskResult"]
    policy = result["x-task-result-policy"]
    assert events["events"]  # 事件登记表已加载

    cancelled_lifecycle = policy["cancelled_state_lifecycle"]
    assert cancelled_lifecycle["default"] == "cancelled"
    assert set(cancelled_lifecycle["interrupted_reasons"]).isdisjoint(
        cancelled_lifecycle["cancelled_reasons"]
    )
    # 动作中止的 stop/board_abort 已经是 interrupted 结论，必须同一张表覆盖。
    assert {"stop", "board_abort"} <= set(cancelled_lifecycle["interrupted_reasons"])
    # 普通取消/暂停超时不得被升级成 interrupted。
    assert {"requested", "pause_timeout", "deadline"} <= set(cancelled_lifecycle["cancelled_reasons"])

    source = {ev["type"]: ev for ev in load_source()["events"]}
    mapping = policy["event_reason_mapping"]
    for state, contract_event in (("failed", "task.failed"), ("cancelled", "task.cancelled")):
        allowed = set(source[contract_event]["payload"]["reason"]["enum"])
        table = mapping[state]
        assert set(table["map"].values()) <= allowed
        assert table["fallback"] in allowed

    # 所有 StopCause 都必须能映射成 task.cancelled 的稳定码，并归入 interrupted。
    cancelled_map = mapping["cancelled"]["map"]
    interrupted = set(cancelled_lifecycle["interrupted_reasons"])
    for cause in (
        "user_voice",
        "user_stop_api",
        "obstacle",
        "watchdog_timeout",
        "param_out_of_range",
        "observation_stale",
        "device_lost",
        "bridge_exit",
        "internal_error",
    ):
        assert cancelled_map[cause] in set(source["task.cancelled"]["payload"]["reason"]["enum"])
        assert cause in interrupted, f"安全停止 {cause} 必须得到 interrupted lifecycle"

    # 实现查的必须是同一份语义，而不是各写一张表。
    assert dict(task_executive._EVENT_FAILED_REASON_MAP) == mapping["failed"]["map"]
    assert task_executive._EVENT_FAILED_REASON_FALLBACK == mapping["failed"]["fallback"]
    assert dict(task_executive._EVENT_CANCELLED_REASON_MAP) == mapping["cancelled"]["map"]
    assert task_executive._EVENT_CANCELLED_REASON_FALLBACK == mapping["cancelled"]["fallback"]
    assert set(task_executive._INTERRUPTED_CANCELLED_REASONS) == interrupted
    # 每个已知的内部原因都必须同时有事件映射与 lifecycle 归类：新增一个原因却
    # 忘了归类时，它会静默落进 default，安全停止就可能被记成普通取消。
    classified = interrupted | set(cancelled_lifecycle["cancelled_reasons"])
    assert set(task_executive._EVENT_CANCELLED_REASON_MAP) == classified


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({"action": "move_distance", "distance": 0.3}, "distance_m"),
        ({"action": "move_distance"}, "distance_m"),
        ({"action": "move_distance", "distance_m": "0.3"}, "distance_m"),
        ({"action": "move_distance", "distance_m": 0}, "distance_m"),
        ({"action": "move_distance", "distance_m": float("inf")}, "distance_m"),
        ({"action": "move_distance", "distance_m": 0.3, "speed_mps": 0}, "speed_mps"),
        ({"action": "move_distance", "distance_m": 0.3, "speed_mps": -0.15}, "speed_mps"),
        ({"action": "move_distance", "distance_m": 0.3, "speed_mps": float("inf")}, "speed_mps"),
        ({"action": "robot_move", "distance_m": 0.3}, "action"),
        ({"action": "move_distance", "distance_m": 0.3, "extra": 1}, "extra"),
    ],
)
def test_task_submit_rejects_bad_parameters_before_unimplemented(body, fragment):
    with pytest.raises(RobotdError) as excinfo:
        _h_task_submit(_ctx(body))
    assert excinfo.value.code is ErrorCode.VALIDATION
    assert fragment in excinfo.value.message


def test_task_submit_valid_request_returns_only_the_executive_task_id():
    """受理响应只能是 ``{task_id}``；动作启动归 Task Executive，handler 只转交。"""
    ctx = _ctx({"action": "move_distance", "distance_m": 0.3, "speed_mps": 0.15})
    result = _h_task_submit(ctx)
    assert result == {"task_id": "t-0001"}
    assert ctx.app.tasks.calls == [(0.3, 0.15, None)]  # type: ignore[attr-defined]
    # 受理与首次 start 是 Task Executive 内的原子转移（GH-86），handler 不再
    # 在锁外调用 motion.start；纵向链由 tests/integration/test_task_move_vertical.py 覆盖。
    assert ctx.app.fake_motion.started == []  # type: ignore[attr-defined]


def test_task_submit_handler_does_not_enforce_runtime_envelope():
    """handler 只转交；量程由 Runtime Guard 在执行边界判定（GH-87）。

    这里用 stub executive 证明 handler 不因数值越界自行拒绝；真实包线判定经
    Task Executive 由 tests/integration/test_runtime_governance.py 覆盖。
    """
    ctx = _ctx({"action": "move_distance", "distance_m": 2.0, "speed_mps": 3.0})
    assert _h_task_submit(ctx) == {"task_id": "t-0001"}


def test_task_submit_rejects_explicit_null_fields():
    for body in (
        {"action": "move_distance", "distance_m": None},
        {"action": "move_distance", "distance_m": 0.3, "speed_mps": None},
    ):
        with pytest.raises(RobotdError) as excinfo:
            _h_task_submit(_ctx(body))
        assert excinfo.value.code is ErrorCode.VALIDATION


def test_no_codex_device_primitives_or_robot_move(tools, spec):
    names = {tool["name"] for tool in tools}
    assert "task_submit" not in names
    assert not any("robot_move" in name or "move_distance" in name for name in names)
    operations = {
        operation.get("operationId")
        for item in spec["paths"].values()
        for operation in item.values()
        if isinstance(operation, dict)
    }
    assert "robot_move" not in operations
