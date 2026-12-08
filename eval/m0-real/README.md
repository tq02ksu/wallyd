---
title: M0 真机验收 — 操作手册
type: project
description: 在装车后的真机上执行 #80（30 ± 3 cm、≤1.0 s 物理停止）与 #51（断串口、板侧看门狗）的操作步骤、取证口径和安全边界。
tags: [eval, robot, robotd, m0, hardware]
domain: robot
project: wallyd
date: 2026-12-02
evidence_level: 手册
---

# M0 真机验收 — 操作手册

本手册只覆盖 **L4 真机执行**。离线链见
[`eval/m0-vertical-chain-2026-12-01.md`](../m0-vertical-chain-2026-12-01.md)（L3）；
模拟、单测、CI 绿都不能替代 L4。

## 0. 前置（缺一项就不开始）

- [ ] 轮子已装、车体有安全测试空间；不会从桌面跌落。
- [ ] 卷尺（或地面标尺）、能录像的手机/相机、秒表。
- [ ] 人工明确授权：上电、运动、拔串口、必要时刷固件。
- [ ] `hello` 回得来，且 `fw` 记录为当前固件（≥ `poc-2.4`）。`proto` 只是构建
      追溯（GH-112 起不再与 `PROTO_VERSION` 比对，也不阻止启动）。
- [ ] 记录现场配置：串口设备、`steps_per_m`、`wheelbase_mm`、`calib_source`、
      `microsteps`、commit。**`steps_per_m` 是装车标定值，不是测试常数。**

只做只读检查：

```bash
python3 eval/m0-real/probe_board.py hello
```

任何 `move` / `watchdog` 都必须显式加 `--allow-motion`。

## 1. 标定（装车后先做，不通过就不测 #80）

`steps_per_m` 决定 `distance_m` 的真实含义。当前板侧出厂默认是占位值
`8000`（`calib_source: default`），**不能当成已标定**，也不能假设它与实际轮组相符。

> 🔴 **2026-12-03 台架实测：200 步 = 1 轮圈**（85 mm 轮径）。反算
> `steps_per_m ≈ 749`，与板侧标称 `8000` **相差约 10.7 倍**。按 `8000` 发
> `distance_m=0.3` 会下发 2400 步，物理上约 **3.2 m**，不是 30 cm。
> 在完成下面的“步/圈”检查前，禁止发任何基于米制距离的动作。

先做**步/圈**检查（台架或架空轮子）：

```bash
# 200 步；确认轮子是否正好一圈（用记号笔在轮上做标记）
python3 eval/m0-real/probe_board.py move --steps 200 --speed 0.05 --allow-motion
```

得到 `steps_per_rev` 后：

```text
steps_per_m_actual = steps_per_rev / (π × 轮径_m)
distance_m_test    = 目标米数 × steps_per_m_actual / hello.steps_per_m
```

再用低速走一次参考距离、用卷尺量，迭代 `distance_m_test`。

板侧 `calib` op 支持 `persist: true`，但 robotd 目前没有公开的标定写入口
（`CalibrationService` 报不可用）。设置/持久化的产品化见 #105；在它落地前，
标定值只能经人工串口或 debug 旁路写入，并把写入方式写进证据。

**未标定时不得把 30 cm 结果写成 PASS**：那只是“下发量正确”，不是“实走正确”。

## 2. #80 D1：30 ± 3 cm

先按 §1 得到 `distance_m_test`；下面的 `0.0281` 只是 2026-12-03 台架
（85 mm 轮、200 步/圈、标称 8000）的**观察值**，换轮组/拨码后必须重算：

```bash
# 先确认链路与固件
python3 eval/m0-real/probe_board.py hello

# 启动 robotd（真串口，不用 --sim）
cd robotd && uv run --locked --extra dev --extra serial \
  python -m robotd serve --serial-port /dev/cu.usbserial-A5069RR4 --http 8787
```

另开一个终端（`distance_m` 用 §1 算出的值，不是固定 0.3）：

```bash
curl -s -X POST localhost:8787/v1/tasks \
  -H 'content-type: application/json' \
  -d '{"action":"move_distance","distance_m":0.0281,"speed_mps":0.03}'
```

取证必须包含：

- 起止标尺照片（能读出毫米）；
- `task_id`、`GET /v1/tasks/{id}` 的终态与 `evidence`；
- 原始 `motion.done`（`attribution`、`reported_steps`）与 `motion.plan`
  （`left_steps`/`right_steps`/`eta_ms`）；
- 实测位移（mm），与 `300 ± 30 mm` 比较；
- 固件、`steps_per_m`、`wheelbase_mm`、commit。

`motion.done` / HTTP 200 / `board_reported` 都**不是** 30 cm 达成；判定只看卷尺。

## 3. #80 D2：“停”到物理停止 ≤ 1.0 s

必须走**本地并行 Safety Word**，不能等普通 ASR `speech.final`、agentd/Codex 或网络。

1. 录像同时拍到轮子和秒表/屏幕；
2. 说“往前走 30 厘米”，等车开始动；
3. 说“停”，以**最后一个可听清的“停”样本结束**为计时起点；
4. 以轮子**实际停止**为终点；
5. 贴 Audio 侧 Safety Word 命中、`safety.stop_requested`、board `motion.aborted`
   的原始事件与时间戳，证明它不以 `speech.final` 为前置。

不看 host `stop` 帧 → `motion.aborted` 的板内延迟代替端到端数字。

## 4. #51：断串口与板侧看门狗

两项证据分贴，不要和 #80 混写。

### 4.1 运动中拔串口

- robotd 必须进入“链路丢失、无法确认物理停稳”的语义（`device.lost` /
  `state: unknown`），**不得**把无法确认的结果写成 `confirmed`；
- 记录 robotd 事件、串口设备变化、可观测的轮子状态。

> 若 USB 同时给板子供电，拔线会直接掉电；这不能当作“板侧看门狗”证据，
> 只能证明掉电停机。需要单独供电或只断数据线时，另记测量方式。

### 4.2 停止心跳 / 断开 host

板侧看门狗是 300 ms。可复现的最小检查：

```bash
python3 eval/m0-real/probe_board.py watchdog \
  --steps 1600 --speed 0.1 --allow-motion
```

它会正常发几条心跳后静默，预期看到：

```text
{"id": 401, "reason": "watchdog", "ev": "motion.aborted", "hb_age_ms": 300}
{"why": "watchdog", "ev": "ena.changed", "state": "released"}
```

取证要贴：最后一条心跳时间、`motion.aborted` 时间、`status` 的
`remaining=0`/`ena=released`，以及人工观察到的轮子停止现象。没有物理观察时，
只能写“板侧报告已停”，不能写“物理停机已确认”。

## 5. 证据记录

每次真机时段新建 `eval/m0-real-<date>.md`，包含：

- 环境（机器、串口、固件、commit、标定值）；
- 每条判据的**原始** TX/RX 或事件 JSON（不是“已验证”）；
- 人工测量值与测量方式；
- 未覆盖项与失败项，明确写出；
- 证据等级：只有真实电机/物理测量才是 L4。

## 6. 不做

- 不在本手册里改产品行为；发现缺口回对应实现票。
- 不用仿真、单测或 milestone 百分比代替 L4。
- 不把 #80/#51 的结果外推到 M1。
