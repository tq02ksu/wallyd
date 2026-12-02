"""模块之间的窄端口。

这些协议刻意只写 M0 真正用到的能力，不为未来模块预留空接口。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, runtime_checkable


@dataclass(frozen=True)
class BoardEvent:
    """一条已通过板侧 wire contract 校验的设备事实。

    ``type`` 只取 ``contracts/board-wire.json`` 的 ``board.*`` 名；它**不是**
    robotd 公开事件名。把板侧事实映射成 RobotTask/公开事件是 Device Adapter 的职责。
    """

    type: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class BoardLinkLost:
    """host 自己观察到的链路丢失，不是板侧发来的 wire event。"""

    reason: str


BoardObservation = BoardEvent | BoardLinkLost


@runtime_checkable
class Clock(Protocol):
    """可注入时钟。测试用可控时钟，生产用系统时钟。"""

    def now_ms(self) -> int: ...

    def monotonic_ns(self) -> int: ...


@runtime_checkable
class BoardPort(Protocol):
    """板侧适配的最小形状。

    串口实现（R11）与仿真板都只暴露这三个动作；上层拿不到串口、GPIO 或固件细节。
    """

    kind: str

    def request(self, op: str, args: dict[str, Any] | None = None, timeout_ms: int = 500) -> Any: ...

    def notify(self, op: str, args: dict[str, Any] | None = None) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class TaskCompletionPort(Protocol):
    """音频会话结束 → 任务收尾。

    AudioRuntime 只报「这一轮结束了、怎么结束的」；该不该把任务标成
    completed / failed / cancelled 由 Task Executive 决定。
    """

    def utterance_finished(self, task_id: str | None, outcome: str, reason: str | None) -> None: ...

    def response_finished(self, task_id: str | None, outcome: str) -> None: ...


@runtime_checkable
class SpeechInputPort(Protocol):
    """音频事实 → robotd 本地输入路由（GH-88）。

    AudioRuntime 只转发事实；Safety Word 判定、简单移动任务与 CognitiveRequest
    的产生都在 robotd 输入路由一侧。该端口不接收 PCM 或设备句柄。
    """

    def utterance_partial(self, utterance_id: str, revision: int, text: str) -> None: ...

    def utterance_final(
        self,
        utterance_id: str,
        text: str,
        stop_reason: str | None,
        no_speech: bool,
    ) -> None: ...

    def safety_word(self, utterance_id: str, text: str, revision: int | None = None) -> None: ...


@runtime_checkable
class MotionEpisodePort(Protocol):
    """动作回合端口（GH-86 fake；GH-89 串口 Device Adapter）。

    ``start`` 登记一个动作回合并通过 ``start_gate`` 检查后才写首帧；``cancel``
    丢弃该回合的本地记录。两者都**不是**物理停止或到位证据；终态结论仍由 Task
    Executive 在契约里给出。

    ``validate_move`` 在受理前做设备侧换算校验（例如 ``steps_per_m`` 缺失或
    ``distance_m`` 小于一步），因此非法意图不会创建任务、也不会写帧。
    """

    kind: str

    def validate_move(self, *, distance_m: float, speed_mps: float | None = None) -> None: ...

    def start(
        self,
        *,
        task_id: str,
        episode_id: str,
        action: str,
        distance_m: float,
        speed_mps: float | None = None,
        start_gate: "MotionStartGatePort | None" = None,
    ) -> None: ...

    def cancel(self, task_id: str) -> None: ...


@runtime_checkable
class MotionStartGatePort(Protocol):
    """lock-scoped 启动许可（GH-87 Runtime Guard）。

    端口在写第一帧（以及后续帧）前调用 ``emit_frame``；返回 False 表示任务已
    终态、链路已断或安全停止已撤销许可，**不得**再写帧。
    """

    task_id: str

    @property
    def revoked(self) -> bool: ...

    def emit_frame(self, write: Callable[[], None]) -> bool: ...


@runtime_checkable
class SystemAnnouncer(Protocol):
    """固定模板的系统播报（暂停超时等）。返回是否真的交给了 TTS。"""

    def announce_pause_expired(self) -> bool: ...
