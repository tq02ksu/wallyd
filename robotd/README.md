# robotd（Python）

Mac mini 移动机器人的**身体运行时**。本目录是 [ADR-0009](../docs/decisions/0009-robotd-python-runtime.md)
确定的 Python 实现；旧的 TypeScript POC 已于 2026-10-23 整体删除，仓库根 `src/` 现在只剩
`modeld.py`、串口桥与板侧调试工具。

> **当前进度：本地 HTTP/WS、事件游标、语音链路与串口 Device Adapter 已实现；感知未实现。**
> 已实现：配置与启动校验、事件归并内核、权威状态、任务表与互斥、能力注册表、生命周期与信号关闭、
> HTTP/WS 传输、语音听/说（依赖常驻音频桥）、串口 hello/运动帧/心跳/板侧运动事实（fake/PTY 离线验证）。
> **未实现或未验证**：真机运动与标定实测（#80/#51）、标定读取与下发、控制隔离（R02，ADR-0010 仍为 proposed）、
> 感知与跟随（R15–R17）。
> 逐项状态以 `robotd.capabilities` 注册表与 [开发计划 §3](../docs/spec/robotd-development-plan.md) 为准；
> 仿真可跑不等于真机验证。

## 装与跑

```bash
cd <wallyd-root>/robotd

# 开发环境（先安装 uv；无需任何硬件）
# 使用本目录 .venv，严格按已提交的 uv.lock 安装依赖
uv sync --locked --extra dev --python 3.11

# 自检：不打开串口、不启子进程、不监听端口
uv run --locked --extra dev python -m robotd check-config --sim
uv run --locked --extra dev python -m robotd health

# 测试
uv run --locked --extra dev python -m pytest tests/unit tests/contract

# 格式检查 / 自动整理（沿用 pyproject.toml 中的 Ruff 配置）
uv run --locked --extra dev ruff format --check src tests
uv run --locked --extra dev ruff format src tests
```

依赖变更后运行 `uv lock` 并提交 `pyproject.toml` 与 `uv.lock`；`.venv` 与工具缓存不提交。
Persona 工程中的 `robot-ci` 工作流对相关 push / PR 与手动触发运行：
Ruff 格式检查、Python 3.11 / 3.14 单元及契约测试、Node 22 契约生成物一致性检查。
这些是无硬件门禁，不能替代真机时序与硬件验收。

`serve` 会真的 bind 回环端口并验证生命周期（收到 SIGINT/SIGTERM 时先走停止路径再退出）。
它同时注册 `contracts/openapi.yaml` 定义的公开 HTTP/WS 面；板侧串口未接入时，依赖板侧的
能力返回 `503 / E_UNAVAILABLE` 并带原因，仿真结果不等于真机验证。

## 配置优先级

内置默认 → 环境变量 → 命令行参数。

| 项 | 默认 | 环境变量 |
| --- | --- | --- |
| 监听地址 | `127.0.0.1`（**只允许回环**，`0.0.0.0` 直接拒绝启动） | `ROBOTD_BIND` |
| HTTP 端口 | `8787` | `ROBOTD_HTTP_PORT` |
| 仿真 | 关 | `ROBOTD_SIM` |
| 串口 | `/dev/cu.usbserial-A5069RR4` | `ROBOTD_SERIAL_PORT` |
| modeld | `http://127.0.0.1:8790` | `ROBOTD_MODELD` |
| 运行产物目录 | `<项目根>/work` | `ROBOTD_WORK_DIR` |

## 与旧 TS 实现的关系（历史）

- 旧的 TypeScript POC 已于 2026-10-23 整体删除，本包是 robotd 的唯一实现。
- **同一个串口只能有一个实际持有者。** 不得同时运行两个 robotd 实例连接真机。
- 对外契约只有一份：[`contracts/openapi.yaml`](../contracts/openapi.yaml)（+ [`contracts/events.json`](../contracts/events.json)）。
  改契约 → `npm run contract:generate` → `npm run contract:check` 必须通过。
- `tests/contract/` 读 `contracts/generated/*.json` 断言「Python 实现 == 契约」，
  与 `contract:check` 的「生成物 == 契约」合起来才闭合。

## 设计约束（改代码前先读）

这几条不是风格偏好，是本项目用真机实测和事故换来的：

1. **状态只有一个写入点**：`core/kernel.py` 的 `_reduce()`。别在 handler / capability 里直接改 `state`。
2. **`mode` 只由 `derive_mode()` 推导**：链路优先于任务。旧 TS 实现把这条抄了五处。
3. **内部时钟不外泄**：`ts_mono_ns` 这类字段只用于进程内排序，`scrub_payload()` 会递归剔除。
4. **不知道就是不知道**：`unknown` / `null` / `unimplemented` 是一等状态。
   电量没接 BMS 就报 `source: unimplemented` 且值为 `null`；编码器没装就 `null`；应发步数不冒充实走。
5. **未实现 ≠ 静默成功**：未就绪的能力报 `503 / E_UNAVAILABLE` 并带原因，不受理后返回虚假完成。
6. **物理动作不自动重试**：超时不代表没执行。
7. **`stop` 是安全旁路**：无审批、幂等、最高优先级；但它**不是**硬件急停，也不代表物理静止。
8. **`paused` 不是 `stop`**：`POST /v1/tasks/{id}/pause|resume` 保持任务不终结，暂停有上限
   （默认 120s，到期转 `cancelled` 并播报）；`stop` 仍能打断 paused，resume 不重签审批。

## 目录

```text
robotd/
  pyproject.toml
  src/robotd/
    __main__.py     # CLI：health / check-config / serve
    app.py          # Composition Root：装配、生命周期、设备注入、信号关闭
    config.py       # 配置与启动校验（回环强制）
    capabilities.py # 能力注册表 + 审批门 + 未声明字段拒绝
    interfaces/     # 端口协议（Clock / BoardPort / TaskCompletionPort / SystemAnnouncer）
    task/           # Task Executive：RobotTask / ActionEpisode 状态转移
    motion/         # Resource Arbiter：base_motion 与 soft 资源准入
    safety/         # 停止原因/确认状态、停止编排、板侧停止上报
    api/
      http.py       # 公开 HTTP 路由（contracts/openapi.yaml 投影）
      ws.py         # WebSocket 握手与帧
      events.py     # 事件订阅、游标补发与 resync
    core/
      errors.py     # 稳定错误码与 HTTP 映射（不把内部故障伪装成 400）
      types.py      # 公开 DTO / 内部记录 / payload 脱敏
      state.py      # 权威状态 + RobotTask/ActionEpisode 记录 + derive_mode 唯一推导
      kernel.py     # 事件归并、原子提交、序号、保留日志、订阅、快照
      audio_runtime.py # 音频事实与会话状态（任务收尾经完成端口交给 Task Executive）
    device/
      audio_bridge.py  # 常驻音频桥适配（ADR-0011）
      sim.py           # 仿真板
      calibration.py   # 标定读写（R11 之前只读为空）
  tests/
    unit/           # 配置、状态、内核、生命周期
    contract/       # Python 实现 ↔ 契约 一致性
    integration/    # 真监听回环端口的 HTTP/WS 测试
    architecture/   # import 契约、legacy allowlist 棘轮、模块边界
```

## 待决策

**R02（控制隔离与所有权）尚未定案**，因此：

- `core/kernel.py` 只用 `threading.RLock` 保证「同一时刻只有一个写入者」，**不声称任何时序保证**；
- 停止端到端 ≤50ms、看门狗 ≤500ms 等目标**未在此实现中验证**；
- 不要基于「Python 线程 == Node worker」的假设写控制路径。

隔离方案见 [ADR-0010](../docs/decisions/0010-robotd-python-control-isolation.md)（proposed，待确认）。
