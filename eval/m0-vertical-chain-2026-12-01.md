---
title: M0 纵向链离线取证（GH-90）
type: project
description: 用 fake serial transport 跑通 M0 的一条完整纵深链（本地指令/submitTask → RobotTask/ActionEpisode → Runtime Guard/base_motion → Serial Motion → 板侧事实 → TaskResult），并归档停止、取消、Safety Word、零帧与门禁的原始输出。
tags: [eval, robot, robotd, m0, fake-transport]
domain: robot
project: wallyd
date: 2026-12-01
evidence_level: L3
---

# M0 纵向链离线取证（GH-90）

## 结论摘要

一条链、一个 `App` composition root、一个 fake serial transport，把 M0 的各块串起来：

```text
本地明确指令 / submitTask(move_distance)
  -> RobotTask + ActionEpisode
  -> RuntimeGuard + base_motion
  -> SerialMotion -> ScriptedBoard（fake Device）
  -> motion.done / motion.aborted
  -> TaskResult
```

| 判据（GH-90 正文） | 结果 | 证据 |
| --- | --- | --- |
| `submitTask(0.3 m, 0.15 m/s)` 返回 task_id，状态与快照一致 | PASS | 阶段 1：`{task_id}`、`GET /tasks` running、`snapshot.task_id/mode/event_seq`、`base_motion` 归属 |
| `motion.done` 后 lifecycle 结束，`goal_achieved=null`，evidence `board_reported` | PASS | 阶段 1：`{"lifecycle":"completed","goal_achieved":null,"evidence":"board_reported"}`，快照回 idle |
| 板侧 `motion.aborted`（watchdog）只收尾动作回合 | PASS | 阶段 5b：`interrupted/board_abort`、帧冻结 |
| 参数非法 / 无链路 / 串口失败零运动帧 | PASS | 阶段 2：400/E_VALIDATION、503/E_UNAVAILABLE、写失败 0 帧；应答超时单独记为「1 次 move 尝试、0 心跳」 |
| 运动中 stop 幂等，停止后无新运动帧 | PASS | 阶段 3：两次 stop 都是 `requested/board_ack=null`，任务逐字段不变，帧数不增 |
| 阻断 `speech.final` 时 Safety Word 仍触发 Safety Stop | PASS | 阶段 4：partial + 确认窗口（0 条 final）与桥并行 `safety_word` 两条入口都停车并冻结帧 |
| 证据分账（目标要求「同一条链上验证」） | PASS | 阶段 7：七条终态路径一张表，见下 |
| 关闭 agentd/Codex 后本地输入/Stop/任务/TTS 可用，基线无麦克风 PCM | PASS（robotd 侧 L3 + agentd 侧真实调用记录） | 阶段 6 + agentd `input-boundary.mjs` |
| import-linter、robotd、contract、agentd 门禁 | PASS（本地可执行项 + CI 四 lane） | 「门禁原始输出」逐项原文；沙箱缺 CPython 3.11 / 回环监听，由 PR #99 CI 覆盖 |
| 不得写成 L4、不得关闭 #80/#51 | 遵守 | 本文全部为 L3 |

设计口径与判据映射见 [GH-90 设计](../docs/design/GH-90.md)。

## 证据等级

- **L3（fake transport / 进程内端到端）**：本文全部判据。
- **不是 L4**：没有真实电机、没有物理位移、没有停止时延测量；`board_reported` 只是
  板侧报告动作回合结束，不等于到达 30 ± 3 cm。
- Swift `SafetyWordEar` 的真实并行旁路仍只有 L2 源码/架构证据；这里证明的是
  「robotd 收到 `safety_word` 事实即停车」。真实音频 → ear → robotd 归 #80。
- 本文不产生、也不替代 #80 / #51 的 L4 证据，不关闭它们。
- 本记录覆盖 #74 的离线验收部分，可作为 **#80 / #51 真机时段开始前的离线前置**；
  它只说明「离线链通了」，真机物理结论仍必须由那两张票各自产生。

## 验证说明（TDD 与稳定性）

- 本票**不改生产代码**，因此没有「先红后绿」的行为翻转：新用例是既有 M0 行为的
  端到端特征化。首轮运行确实红过两次，暴露的都是夹具口径而非产品缺陷——
  ① 连续注入的两句合成语音落在默认 `inter_utterance_ms=300` 防抖窗口内，
  ② 播报期间的新一轮语音被 barge-in 门控判成 `speaking`。处理方式是修正夹具参数
  与用例顺序（并在记录里写明），**没有放宽任何产品行为或断言**。
- 计时相关断言（stop/终态后 0.2 s 帧冻结、Safety Word 150 ms 确认窗口）连续
  5 次运行 14 条用例全部通过，未见抖动。
- 取证脚本不是「恒真打印」：把 `motion.done` 的 `evidence` 期望从
  `board_reported` 改成 `unknown` 后，脚本以 `RESULT: FAIL (1 项)`、退出码 1 结束。
- 证据不依赖工作树残留：`git archive HEAD`（`c14ae9a`）解包到空目录（无 `.git`、
  `node_modules`、`work/`、`__pycache__`）后复跑，链脚本 `RESULT: PASS`，14 条
  集成用例 `[100%]`。

## 环境

- 脚本：`python3`（本沙箱 3.10.12；CI 用 robotd 锁定的 3.11）。脚本只依赖标准库 +
  robotd 源码，无需 pytest / Node / 硬件。
- fake transport：`robotd/tests/helpers.py::ScriptedBoard`，`hello.steps_per_m=8000`
  （fake 板声明的换算常数，不是硬件标定）。
- 包线：默认软件上界 `max_distance_m=1.0` / `max_speed_mps=0.5`（未用环境变量覆盖）。
- 本地语音用例把 `inter_utterance_ms` 设为 0：夹具连续注入合成语音事实，没有真实
  音频的轮间静音；该防抖窗口由既有音频测试覆盖。

## 原始输出：取证脚本

命令（仓库根目录）：

```bash
python3 eval/m0-vertical-chain/run_m0_chain.py
```

输出（原文，退出码 0）：

```text
GH-90 M0 纵向链离线取证 — L3 fake transport（非 L4，不替代 #80/#51）
python: 3.10.12

== 1) submitTask(move_distance, 0.3 m, 0.15 m/s) → motion.done → TaskResult ==
submit 返回: {"task_id": "t-0001"}
GET /v1/tasks/{id}: {"cancelable": true, "capability": "task_submit", "episode": {"action": "move_distance", "episode_id": "e-t-0001", "finished_at": null, "outcome": null, "started_at": 1796115792922, "task_id": "t-0001"}, "exclusivity": "motion", "progress": 0.0, "started_at": 1796115792922, "state": "running", "task_id": "t-0001"}
snapshot: {"devices": {"audio": "unknown", "camera": "unknown", "esp32": "ready", "pump": "unknown"}, "event_seq": 3, "mode": "moving", "task_id": "t-0001"}
  PASS  submit 只返回 task_id
  PASS  任务 running 且回合 action=move_distance
  PASS  快照 task_id/mode 与任务一致
  PASS  快照 event_seq 与内核一致
  PASS  base_motion 归当前任务
  PASS  串口写出一次 move（2400 步 @ 8000 steps/m, speed=0.15）
motion.plan: {"episode_id": "e-t-0001", "eta_ms": 200, "left_steps": 2400, "right_steps": 2400, "task_id": "t-0001"}
  PASS  motion.plan 只声明计划步数
  PASS  运动期有 velocity 心跳
GET /v1/tasks/{id} after motion.done: {"cancelable": true, "capability": "task_submit", "episode": {"action": "move_distance", "episode_id": "e-t-0001", "finished_at": 1796115792925, "outcome": "completed", "started_at": 1796115792922, "task_id": "t-0001"}, "exclusivity": "motion", "finished_at": 1700000000000, "progress": 1.0, "result": {"evidence": "board_reported", "goal_achieved": null, "lifecycle": "completed"}, "started_at": 1796115792922, "state": "completed", "task_id": "t-0001"}
snapshot after motion.done: {"event_seq": 5, "mode": "idle", "task_id": null}
  PASS  lifecycle=completed 但 goal_achieved=null, evidence=board_reported
  PASS  ActionEpisode 收尾为 completed
  PASS  快照回到 idle 且释放 task_id
  PASS  终态后不再有运动帧
  PASS  晚到 motion.done 只进日志，不改终态
task 事件序列: ["task.started", "task.completed"]

== 2) 参数非法、无链路、串口失败 → 零运动帧 ==
非法参数错误: {"code": "E_VALIDATION", "details": {"field": "distance_m", "steps_per_m": 8000.0}, "http_status": 400}
  PASS  非法参数 → E_VALIDATION
  PASS  非法参数不建任务、不推进 event_seq
  PASS  非法参数零运动帧
板侧未就绪：状态保持 starting（None）
无 Motion 适配错误: {"code": "E_UNAVAILABLE", "http_status": 503}
  PASS  无链路 → E_UNAVAILABLE(503)，不建任务
串口写失败后的任务: {"result": {"error": {"code": "E_LINK", "message": "串口写入失败：broken pipe"}, "evidence": "unknown", "goal_achieved": null, "lifecycle": "failed", "reason": "link_lost"}, "state": "failed"}
  PASS  串口写失败 → E_LINK 且任务失败、无 goal
  PASS  串口写失败零运动帧
move 已写出但无应答的帧: [["move", {"left": 2400, "right": 2400, "speed": 0.15}]]
  PASS  应答超时：只有一次 move 尝试、没有心跳

== 3) 运动中 stop（幂等）→ 帧冻结 ==
第一次 stop: {"at": 1700000000000, "board_ack": null, "cause": "user_voice", "ok": true, "state": "requested", "stopped": true, "stopped_tasks": 1}
任务终态: {"cancelable": true, "capability": "task_submit", "episode": {"action": "move_distance", "episode_id": "e-t-0001", "finished_at": 1796115793354, "outcome": "interrupted", "reason": "user_voice", "started_at": 1796115793352, "task_id": "t-0001"}, "exclusivity": "motion", "finished_at": 1700000000000, "progress": 0.0, "result": {"evidence": "unknown", "goal_achieved": null, "lifecycle": "interrupted", "reason": "user_voice"}, "started_at": 1796115793351, "state": "cancelled", "task_id": "t-0001"}
  PASS  stop 只报 requested（无匹配应答不称 confirmed）
  PASS  板侧收到一帧 stop
  PASS  任务 interrupted 且 goal_achieved=null
  PASS  停止后不再有运动帧
  PASS  重复 stop 幂等（结论一致、任务不变、帧不增）

== 4) 阻断 speech.final → Safety Word 仍停车 ==
  PASS  partial 命中后、确认窗口前仍未停车
speech.final 事件数: 0
  PASS  全程没有 speech.final
safety.stop_requested: {"cause": "user_voice", "detail": "Safety Word：停", "episode_id": "e-t-0001", "state": "requested", "task_id": "t-0001"}
  PASS  Safety Word 触发 user_voice 停止
  PASS  任务 interrupted
  PASS  停车后不再有运动帧
  PASS  第二条路径写出新的 move 帧
  PASS  第二条路径已有新心跳（停车发生在运动中）
桥并行 safety_word 后的任务: {"result": {"evidence": "unknown", "goal_achieved": null, "lifecycle": "interrupted", "reason": "user_voice"}, "state": "cancelled"}
  PASS  桥并行 safety_word 事实同样停车（无 partial/final）
  PASS  第二条停止路径后帧仍冻结

== 5) 任务取消（DELETE /v1/tasks/{id}） ==
取消结果: {"result": {"evidence": "unknown", "goal_achieved": null, "lifecycle": "cancelled", "reason": "requested"}, "state": "cancelled"}
  PASS  取消 → cancelled / requested（不是安全停止）
  PASS  取消运动任务联动板侧 stop
  PASS  取消后不再有运动帧

== 5b) 板侧 motion.aborted（watchdog） ==
motion.aborted 后的任务: {"result": {"evidence": "board_reported", "goal_achieved": null, "lifecycle": "interrupted", "reason": "board_abort"}, "state": "cancelled"}
  PASS  板侧中止 → interrupted/board_abort，goal_achieved=null，evidence=board_reported
  PASS  板侧中止后不再有运动帧

== 6) 关闭 agentd/Codex：本地输入、Stop、任务、TTS ==
  PASS  本地明确指令建任务（不经 agentd）
  PASS  本地指令下发 move 帧
cognitive.request payload: {"context": {"source": "voice", "stop_reason": "silence"}, "request_id": "cog-2c0b777890cf", "text": "把桌上的杯子拿过来", "utterance_id": "utt-m0-cognitive"}
  PASS  复杂文本生成本地 cognitive.request（无音频字段）
  PASS  事件流里没有 PCM/realtime/localAudio 类事件
  PASS  本地 Stop 收尾任务
  PASS  本地 Stop 后帧冻结
TTS 下发: [{"cmd": "stop_speak", "reason": "stop"}, {"cmd": "speak", "response_id": "tts-bf69c5a0", "text": "等太久了，我先停下了。"}]
  PASS  TTS 固定模板仍可用
  PASS  robotd 本地路径无任何出站连接

== 7) 证据分账：lifecycle / goal_achieved / evidence / reason ==
  done: {"evidence": "board_reported", "goal_achieved": null, "lifecycle": "completed"}
  stop: {"evidence": "unknown", "goal_achieved": null, "lifecycle": "interrupted", "reason": "user_voice"}
  safety_word: {"evidence": "unknown", "goal_achieved": null, "lifecycle": "interrupted", "reason": "user_voice"}
  board_abort: {"evidence": "board_reported", "goal_achieved": null, "lifecycle": "interrupted", "reason": "board_abort"}
  cancel: {"evidence": "unknown", "goal_achieved": null, "lifecycle": "cancelled", "reason": "requested"}
  move_timeout: {"error": {"code": "E_TIMEOUT", "message": "板侧 move 应答超时"}, "evidence": "unknown", "goal_achieved": null, "lifecycle": "failed", "reason": "timeout"}
  write_failure: {"error": {"code": "E_LINK", "message": "串口写入失败：broken pipe"}, "evidence": "unknown", "goal_achieved": null, "lifecycle": "failed", "reason": "link_lost"}
  PASS  任何终态都不宣称 goal_achieved
  PASS  只有收到板侧事实的路径标 board_reported
  PASS  安全停止 / 取消 / 失败一律 evidence=unknown
  PASS  安全停止与 Safety Word 同为 interrupted/user_voice
  PASS  调用方取消是 cancelled/requested（不冒充安全停止）
  PASS  串口失败按错误码分账（E_TIMEOUT / E_LINK）

RESULT: PASS — 全部判据在 fake transport 上成立（L3）
```

脚本把 `socket.socket.connect` 替换成「记录并失败」，因此「无出站连接」不是靠读源码
推断，而是本地路径真的没有连过 agentd/模型服务。

### 证据分账（阶段 7 汇总）

| 终态路径 | lifecycle | goal_achieved | evidence | reason / error |
| --- | --- | --- | --- | --- |
| `motion.done`（板侧报告动作结束） | `completed` | `null` | `board_reported` | — |
| 运动中 stop（user_voice） | `interrupted` | `null` | `unknown` | `user_voice` |
| Safety Word（Speech.final 被阻断） | `interrupted` | `null` | `unknown` | `user_voice` |
| 板侧 `motion.aborted`（watchdog） | `interrupted` | `null` | `board_reported` | `board_abort` |
| 任务取消 `DELETE /v1/tasks/{id}` | `cancelled` | `null` | `unknown` | `requested` |
| 板侧 move 应答超时 | `failed` | `null` | `unknown` | `timeout` / `E_TIMEOUT` |
| 串口写失败 | `failed` | `null` | `unknown` | `link_lost` / `E_LINK` |

七条路径里 `goal_achieved` 恒为 `null`；`board_reported` 只出现在**真的收到板侧事实**
的两条；安全停止/取消/失败一律 `unknown`——这就是「停下来了」不等于「到目标了」、
「字节写成功」不等于「物理已停」的机器可读形式。

## 门禁原始输出（当前容器复核，2026-12-01）

> 运行环境：`python3` 3.10.12。沙箱没有可执行的 CPython 3.11，因此复用主仓库
> `robotd/.venv` 的 3.11 `site-packages`（pytest 9 / ruff）并把该 venv 的 `ruff`
> 二进制直接用于格式与 lint；pytest 9 在 3.10 下另需一个 `exceptiongroup` 兼容
> shim，CI 的 3.11 不使用它。`uv run --locked …` 因 `HOME` 下的 uv 缓存只读无法
> 启动，故逐条执行等价命令。失败项都给基线对比，**不把环境失败写成通过**。

### contract

```text
$ npm run contract:check

> wallyd@0.1.0 contract:check
> node contracts/tools/check.mjs

OK contract toolchain 校验通过（robotd 4 个生成物 + agentd 生成物 + 双契约语义断言 + agentd 类型派生链 3 项）
```

### import-linter（离线等价门禁）

```text
$ python3 scripts/ci/check_imports.py --root .
import contract ok
```

### robotd：ruff

```text
$ (cd robotd && ruff format --check src tests)
89 files already formatted

$ (cd robotd && ruff check src tests)
All checks passed!

$ (cd robotd && ruff check --config pyproject.toml ../src ../eval ../firmware)
All checks passed!
```

### robotd：GH-90 十四条例

```text
$ (cd robotd && python3 -m pytest tests/integration/test_m0_vertical_chain.py -q)
..............                                                           [100%]
# 14 条用例；本轮连续 3 次全部通过
```

### robotd：全量 pytest（沙箱受限）

```text
$ (cd robotd && python3 -m pytest --tb=no -q)        # 本分支
10 failed, 674 passed, 34 errors
# pytest 9 + 3.10 shim 不打印末行统计；计数来自 short summary：
# 10 个 FAILED = test_approval_gate.py 9 + test_api_http.py 1
# 34 个 ERROR 全在 test_api_http.py，traceback 停在 socket.listen → PermissionError
```

这两个文件本分支未改动，且同一解释器在 `origin/main`（`d6496dc`）上得到同一集合：

```text
$ git diff d6496dc -- robotd/tests/contract/test_approval_gate.py \
    robotd/tests/integration/test_api_http.py
（无输出）

$ (cd <origin/main d6496dc 解包目录>/robotd && python3 -m pytest \
    tests/contract/test_approval_gate.py tests/integration/test_api_http.py -q)
10 failed, 4 passed, 34 errors
```

### agentd

```text
$ npm --prefix agentd run typecheck
> tsc --noEmit                                                # 退出码 0

$ npm --prefix agentd test
…（单元套件 1024 条 ok 之后）
Error: listen EPERM: operation not permitted 127.0.0.1        # tests/unit/http.mjs
```

不经过 `listen()` 的套件单独跑通。其中 `input-boundary.mjs` 是「基线无麦克风 PCM」的
真实调用记录：桥 → `RunService` → `HarnessExecutor` 真的被调用一次，发给模型的参数
只有文本/标识字段：

```text
$ (cd agentd && node --experimental-strip-types tests/unit/input-boundary.mjs)      # 全部通过
$ (cd agentd && node --experimental-strip-types tests/unit/event-templates.mjs)     # 全部通过
$ (cd agentd && node --experimental-strip-types tests/contract/event-payloads.mjs)  # 全部通过
$ (cd agentd && node --experimental-strip-types tests/contract/router.mjs)          # 全部通过
```

### 静态门禁、文档与 diff

```text
$ bash scripts/ci/check-static.sh
OK 文档检查通过（89 篇 Markdown，链接与索引登记一致）
Baseline validation passed
Source lint passed: 51 Node, 17 shell, 118 Python, 23 JSON, 3 YAML
task/action contract checks passed

$ npm run docs:check
OK 文档检查通过（89 篇 Markdown，链接与索引登记一致）

$ git diff --check
（无输出，退出码 0）
```

### 沙箱限制

- 没有可执行的 CPython 3.11：`uv run --locked` 在读取锁文件前就因只读 uv 缓存退出。
  等价命令已逐条执行（上节），`robotd` lane 的最终判定以 CI 为准。
- 回环监听被禁用：`socket.listen()` / `listen()` 返回 `EPERM`。受影响的是
  `test_api_http.py`（34 error + 1 failure）、`test_approval_gate.py`（9 failure）
  与 agentd 的 `tests/unit/http.mjs`；agentd 其余 1024 条断言通过。
- 以上两项在 `origin/main` 上同样复现（同一失败集合），不是本分支引入。

### CI（PR #99 质量门禁，合并树 `cc7dee4`）

沙箱补不齐的两项（回环监听、macOS Swift 编译）由 CI 覆盖。PR #99 的 Quality 运行
`46615175852` 在合并树 `cc7dee4`（`c14ae9a` × `d6496dc`）上给出：

```text
static=success
robotd=success
agentd=success
integration=success
apple=abandoned

Quality gate failed:
  apple: abandoned
```

四个代码 lane 全绿。`robotd` lane 的原始输出（job 142530271085）：

```text
[robotd] import contracts
import contract ok
[robotd] ruff format
89 files already formatted
[robotd] ruff check
All checks passed!
[python] ruff check src eval firmware
All checks passed!
[robotd] pytest
........................................................................ [ 10%]
...
.....................................................................    [100%]
```

即 `uv sync --locked --extra dev --python 3.11` 之后的完整 pytest 全绿（本地同树收集
718 条，含本票新增的 14 条），说明沙箱里的 `listen EPERM` 确实是环境限制。

`apple` 不是代码失败：job 在 15 分钟超时内没有被分配 macOS 宿主 runner
（annotation：`The job was not acquired by Runner of type hosted even after multiple
attempts`；GitHub 同时提示 `Due to capacity constraints, jobs targeting macOS arm64
runners may experience longer queue times`）。本票不修改 Swift，也不修改质量门禁来
绕过它；重跑该 lane 需要 `actions:write`（此前的 token 调用返回 403
`Resource not accessible by personal access token`），下一次推送也会触发新的运行。

### 历史复核（第二至四轮容器）

这几次只是换了容器复跑同一工作树内容，用来确认证据可重跑；没有代码改动，结论与
上节一致。逐字原文可用 `git show c14ae9a:eval/m0-vertical-chain-2026-12-01.md`、
`git show 7e9e7f3:…`、`git show 0cf49d9:…` 取回。

| 轮次 | 环境 | 复跑项 | 结果 |
| --- | --- | --- | --- |
| 第二轮 | 无 3.11 / 无 pytest | 链脚本、contract、import、static、agentd typecheck | 全通过；robotd/agentd lane 因只读 uv 缓存与 `listen EPERM` 未运行 |
| 第三轮 | 3.10 + 3.11 site-packages + shim | 全部门禁 | 链脚本 PASS；14 条 ×5 通过；全量 pytest 10F/674P/34E 与基线一致；CI 四 lane success |
| 第四轮 | 同第三轮 | 链脚本、14 条 ×3、contract/import/ruff/pytest/agentd/static/docs | 同上，无变化 |

## 已知缺口（不在本票修）

1. **#98 板侧事实归属**：`motion.done` 不带 `task_id`，晚到事实会退到「最近一个动作」。
   本链同一时刻只保留一个动作回合，绕开而不掩盖它。
2. **本地指令被拒是静默的**：`前进5米`（超 1.0 m 软件包线）在链上表现为
   「无任务、无事件、无反馈」；本票钉住「不建任务 / 不降级成 CognitiveRequest / 零帧」，
   并把可观测性缺口留给 M1（见 #88 评审记录）。
3. **`reported_steps` 无消费者**：板侧回读步数与计划步数没有比对（#98 附带记录）。
4. **Swift `SafetyWordEar` 并行旁路仍是 L2**：本文不升级它的证据等级。

## 复现

```bash
# L3 取证（无 pytest / Node / 硬件）
python3 eval/m0-vertical-chain/run_m0_chain.py

# CI 门禁
npm ci
npm run contract:check
(cd robotd && uv sync --locked --extra dev --python 3.11)
(cd robotd && uv run --locked python -m pytest -q)
(cd agentd && npm ci && npm test)
bash scripts/ci/run-gates.sh
```
