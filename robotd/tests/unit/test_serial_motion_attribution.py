"""GH-98：板侧动作事实的归属（L2，纯离线）。

缺陷形状（修复前）：``SerialMotion.handle_board_event()`` 在「没有进行中的动作」
时回退到 ``_moves`` 里的历史回合，并取 ``moves[-1]``。``_cleanup()`` 又从不删除
``_moves`` 的记录，于是——

    A 启动 → A 超时/被放弃（记录仍在 ``_moves``）
    B 启动 → ``_active`` 里还有 A，``moves[-1]`` 是 B
    A 的 ``motion.done`` 晚到 → 被记到 B 上 → B 以 ``completed`` 收尾（**假成功**）

修复后的规则：板侧推送**只按自己声明的请求 id 归属**，绝不按「最近一次动作」猜。
本文件逐条锁住这个规则，包括「无法归属时必须丢弃」这一条——它的价值在于
**少记**一条事实，而不是记错一条事实。

全部断言都是 L2：不驱动电机、不打开串口、不碰真板。
"""

from __future__ import annotations

import pytest

from robotd.core.errors import ErrorCode, RobotdError
from robotd.device.motion import SerialMotion
from tests.helpers import ScriptedBoard


def make_motion(board: ScriptedBoard) -> tuple[SerialMotion, list[dict]]:
    facts: list[dict] = []
    motion = SerialMotion(
        board,
        steps_per_m=lambda: 8000.0,
        heartbeat_hz=20.0,
        board_reply_timeout_ms=200,
        on_motion_event=lambda _event, payload: facts.append({**payload, "_event": _event}),
    )
    board.set_event_handler(motion.handle_board_event)
    return motion, facts


def request_id_of(motion: SerialMotion, task_id: str) -> int:
    """从 ``started`` 诊断历史里取该任务动作回合的请求 id（None 视为测试写错）。"""
    match = [item for item in motion.started if item["task_id"] == task_id]
    assert match, f"没有 {task_id} 的 start 记录"
    request_id = match[-1]["request_id"]
    assert isinstance(request_id, int), f"{task_id} 没有绑定请求 id：{match[-1]}"
    return request_id


# ---------------------------------------------------------------- GH-98 本体
def test_late_done_of_abandoned_round_never_lands_on_the_running_one():
    """GH-98 的原形状：A 的终点事实晚到，绝不能把正在跑的动作 B 变成 completed。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        # A：写帧成功但应答超时 → 本地放弃这个回合（等价于「stop 后再起新一轮」）
        board.move_error = RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时")
        with pytest.raises(RobotdError):
            motion.start(task_id="A", episode_id="ep-A", distance_m=0.3)
        request_id_a = request_id_of(motion, "A")

        board.move_error = None
        motion.start(task_id="B", episode_id="ep-B", distance_m=0.3)

        # A 的 motion.done 晚到（板侧其实跑完了）
        assert motion.handle_board_event("motion.done", {"id": request_id_a, "steps": 2400}) is True

        assert [fact["task_id"] for fact in facts] == ["A"], "事实只能落在它自己的回合上"
        assert facts[0]["attribution"] == "late"
        assert motion.attribution[-1]["consumed"] is True

        # B 仍在进行：它自己的终点事实才收尾
        assert (
            motion.handle_board_event("motion.done", {"id": request_id_of(motion, "B"), "steps": 2400})
            is True
        )
        assert [(fact["task_id"], fact["attribution"]) for fact in facts] == [
            ("A", "late"),
            ("B", "exact"),
        ]
    finally:
        motion.close()


def test_abort_of_abandoned_round_does_not_interrupt_the_running_one():
    """同样的形状走 ``motion.aborted``：A 的中止事实不得把 B 记成被打断。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        board.move_error = RobotdError(ErrorCode.TIMEOUT, "板侧 move 应答超时")
        with pytest.raises(RobotdError):
            motion.start(task_id="A", episode_id="ep-A", distance_m=0.3)
        request_id_a = request_id_of(motion, "A")

        board.move_error = None
        motion.start(task_id="B", episode_id="ep-B", distance_m=0.3)

        assert motion.handle_board_event("motion.aborted", {"id": request_id_a, "reason": "watchdog"}) is True
        assert [(fact["task_id"], fact["reason"]) for fact in facts] == [("A", "board_abort")]
    finally:
        motion.close()


# ---------------------------------------------------------------- 不猜
def test_unlabelled_fact_with_two_running_rounds_is_dropped_not_guessed():
    """没有 id 且两个回合都在跑 → 丢弃。修复前这里会稳定地记到最后一个上。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        motion.start(task_id="A", episode_id="ep-A", distance_m=0.3)
        motion.start(task_id="B", episode_id="ep-B", distance_m=0.3)

        assert motion.handle_board_event("motion.done", {"steps": 2400}) is False
        assert facts == []
        assert motion.attribution[-1] == {
            "event": "motion.done",
            "id": None,
            "attribution": "ambiguous",
            "task_id": None,
            "consumed": False,
        }
    finally:
        motion.close()


def test_unlabelled_fact_after_terminal_is_dropped_instead_of_replayed():
    """没有 id 且没有进行中的回合 → 丢弃，不再回捞 ``_moves`` 的历史记录。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        motion.start(task_id="A", episode_id="ep-A", distance_m=0.3)
        motion.cancel("A")

        assert motion.handle_board_event("motion.done", {"steps": 2400}) is False
        assert facts == []
        assert motion.attribution[-1]["attribution"] == "no_target"
    finally:
        motion.close()


def test_fact_with_unknown_id_is_dropped_even_with_a_running_round():
    """id 对不上任何已知回合 → 丢弃；不因为「恰好有一个在跑」就收下它。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        motion.start(task_id="B", episode_id="ep-B", distance_m=0.3)

        assert motion.handle_board_event("motion.done", {"id": 9999, "steps": 2400}) is False
        assert facts == []
        assert motion.attribution[-1]["attribution"] == "unknown_id"
    finally:
        motion.close()


def test_bool_and_float_ids_are_not_treated_as_request_ids():
    """``True == 1`` 会误匹配 id=1 的动作；非整数 id 来源不可信，一律当作没有 id。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        motion.start(task_id="A", episode_id="ep-A", distance_m=0.3)
        motion.start(task_id="B", episode_id="ep-B", distance_m=0.3)

        assert motion.handle_board_event("motion.done", {"id": True, "steps": 2400}) is False
        assert motion.handle_board_event("motion.done", {"id": 2.0, "steps": 2400}) is False
        assert facts == []
    finally:
        motion.close()


# ---------------------------------------------------------------- 老固件兼容
def test_unlabelled_fact_with_exactly_one_running_round_is_attributed_as_inferred():
    """FW < ``poc-2.2`` 不带 id，但此刻只有一个动作在跑 → 归属唯一，可用但要标 inferred。"""
    board = ScriptedBoard()
    motion, facts = make_motion(board)
    try:
        motion.start(task_id="A", episode_id="ep-A", distance_m=0.3)

        assert motion.handle_board_event("motion.done", {"steps": 2400}) is True
        assert [(fact["task_id"], fact["attribution"]) for fact in facts] == [("A", "inferred")]
    finally:
        motion.close()


# ---------------------------------------------------------------- 记录有界
def test_closed_rounds_are_bounded_so_moves_cannot_grow_forever():
    """``_moves`` 必须在终态后清空；已终结记录只在有界窗口里留 id。"""
    board = ScriptedBoard()
    motion, _facts = make_motion(board)
    try:
        for index in range(40):
            task_id = f"T{index}"
            motion.start(task_id=task_id, episode_id=f"ep-{index}", distance_m=0.01)
            motion.cancel(task_id)

        assert motion._moves == {}, "终态回合不得留在 _moves 里（GH-98 的根因之一）"
        assert len(motion._closed) == 32, "已终结记录必须有界"
    finally:
        motion.close()
