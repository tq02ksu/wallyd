#!/usr/bin/env node
// 校验「唯一契约」没有被绕过：
//   openapi.yaml + events.json 生成的 openapi.json / mcp-tools.json / robotd-types.ts / robotd-events.json
//   与仓库里的 generated/ 内容完全一致；并做一组不与生成物比较的**语义断言**。
// 用法：npm run contract:check
//
// 语义断言（防的是「生成一致但契约本身错了」）：
//   1. 公开操作里不得出现 debug/串口/硬件原语标签；estop 不得出现在 v1 公开面
//   2. 事件登记表不得登记 board.* 原始串口行
//   3. 状态快照必须带 event_seq；Task.state 必须含 accepted
//   4. servers 不得写 0.0.0.0（robotd 只绑回环）
//   5. 审批属性必须显式：物理动作要 true，stop 必须 false
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { parse } from 'yaml';
import { oas30ComplianceProblems } from './oas30.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');

// agentd 响应体里「由实现自己构造」的类型必须从生成物派生，不许手抄。
// 放在模块顶层：3.5 段要查它们，末尾的成功信息也要报数量。
// 只列这三个——其余服务端内部行（*Row / *Options）不对应任何 schema，硬绑是噪声。
const AGENTD_TYPE_AUTHORS = [
  { file: 'overview.ts', name: 'HarnessInfo', schema: 'HarnessStatus' },
  { file: 'overview.ts', name: 'Issue', schema: 'Issue' },
  { file: 'events.ts', name: 'EventView', schema: 'EventView' },
];

// ---------------------------------------------------------------- 1. 生成物一致性
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'robot-contracts-check-'));
const gen = spawnSync(process.execPath, [path.join(ROOT, 'tools', 'generate.mjs')], {
  env: {
    ...process.env,
    CONTRACT_OPENAPI_YAML: path.join(ROOT, 'openapi.yaml'),
    CONTRACT_EVENTS_JSON: path.join(ROOT, 'events.json'),
    CONTRACT_OUT_DIR: TMP,
  },
  encoding: 'utf8',
});

if (gen.status !== 0) {
  console.error(gen.stderr || gen.stdout);
  fs.rmSync(TMP, { recursive: true, force: true });
  process.exit(1);
}
// 生成器对旧布尔写法只报 warning（不红）；转发出去，别让迁移护栏静默。
if (gen.stderr) process.stderr.write(gen.stderr);

const files = ['openapi.json', 'mcp-tools.json', 'robotd-types.ts', 'robotd-events.json'];
let failed = false;
for (const file of files) {
  const want = fs.readFileSync(path.join(TMP, file), 'utf8');
  const target = path.join(ROOT, 'generated', file);
  if (!fs.existsSync(target)) {
    console.error(`FAIL generated/${file} 不存在；先跑 npm run contract:generate`);
    failed = true;
    continue;
  }
  const have = fs.readFileSync(target, 'utf8');
  if (want !== have) {
    console.error(`FAIL generated/${file} 与 openapi.yaml/events.json 生成结果不一致；先跑 npm run contract:generate`);
    failed = true;
  }
}

fs.rmSync(TMP, { recursive: true, force: true });

// ---------------------------------------------------------------- 2. 语义断言
const spec = parse(fs.readFileSync(path.join(ROOT, 'openapi.yaml'), 'utf8'));
const events = JSON.parse(fs.readFileSync(path.join(ROOT, 'events.json'), 'utf8'));
const boardWire = JSON.parse(fs.readFileSync(path.join(ROOT, 'board-wire.json'), 'utf8'));
const semantic = [];

// 2.0 板侧 wire event 与公开事件是两份契约，但都必须有清晰边界。
{
  if (!Number.isInteger(boardWire.protocol) || boardWire.protocol <= 0) {
    semantic.push('board-wire.json 必须有正整数 protocol');
  }
  const seen = new Set();
  for (const ev of boardWire.events ?? []) {
    if (typeof ev.type !== 'string' || !ev.type.startsWith('board.')) {
      semantic.push(`board-wire.json 事件必须使用 board.* 命名空间：${JSON.stringify(ev.type)}`);
      continue;
    }
    if (seen.has(ev.type)) semantic.push(`board-wire.json 事件重复：${ev.type}`);
    seen.add(ev.type);
    if (!ev.fields || typeof ev.fields !== 'object') {
      semantic.push(`board-wire.json ${ev.type} 缺 fields 对象`);
    }
  }
  if (seen.size === 0) semantic.push('board-wire.json 没有登记任何板侧事件');
}

// 2.1 公开面不许有硬件原语 / estop
const BANNED_OPS = /estop|gpio|pin_|pwm|serial|ena_|motor_|drive_|raw_/i;
for (const [route, item] of Object.entries(spec.paths ?? {})) {
  for (const method of ['get', 'post', 'put', 'delete', 'patch']) {
    const op = item[method];
    if (!op) continue;
    if ((op.tags ?? []).includes('debug')) continue;
    const id = op.operationId ?? '';
    if (BANNED_OPS.test(id)) semantic.push(`公开操作 ${id}（${method.toUpperCase()} ${route}）命中硬件原语/estop 黑名单`);
    if (route.includes('0.0.0.0')) semantic.push(`路由 ${route} 出现了 0.0.0.0`);
  }
}

// 2.2 事件登记表不许登记 board.* 原始串口行
for (const ev of events.events ?? []) {
  if (/^board\./.test(ev.type)) semantic.push(`events.json 登记了原始串口行事件 ${ev.type}（应留在 debug 旁路）`);
}

// 2.2b 每个事件类别必须在 docs/spec/robotd-interface-contract.md §6.2 的类别表出现。
// events.json 的 notes 要求新增事件同步更新该表；把它变成门禁，避免 GH-88 的
// cognitive.request 那类「契约加了、文档没加」回归。类别只需至少一个具体事件名出现。
{
  const docPath = path.join(ROOT, '..', 'docs', 'spec', 'robotd-interface-contract.md');
  const doc = fs.existsSync(docPath) ? fs.readFileSync(docPath, 'utf8') : '';
  const start = doc.indexOf('### 6.2');
  const end = start === -1 ? -1 : doc.indexOf('\n## ', start);
  const section = start === -1 ? '' : doc.slice(start, end === -1 ? undefined : end);
  if (!section) {
    semantic.push('docs/spec/robotd-interface-contract.md 找不到 §6.2 事件类别表：契约类别无法核对');
  } else {
    const byCategory = new Map();
    for (const ev of events.events ?? []) {
      if (!ev.category) continue;
      if (!byCategory.has(ev.category)) byCategory.set(ev.category, []);
      byCategory.get(ev.category).push(ev.type);
    }
    for (const [category, types] of byCategory) {
      if (!types.some((t) => section.includes(t))) {
        semantic.push(
          `§6.2 类别表漏了 category=${category}（${types.slice(0, 3).join(', ')}）；` +
            '新增事件必须同步更新事件类别表',
        );
      }
    }
  }
}

// 2.3 状态快照必须有 event_seq；Task.state 必须含 accepted
const stateReq = spec.components?.schemas?.RobotState?.required ?? [];
if (!stateReq.includes('event_seq')) semantic.push('RobotState.required 缺 event_seq（WS 游标无法建立）');
const taskStates = spec.components?.schemas?.TaskState?.enum ?? [];
for (const s of ['accepted', 'running', 'paused', 'completed', 'failed', 'cancelled']) {
  if (!taskStates.includes(s)) semantic.push(`TaskState.enum 缺 ${s}`);
}
// GH-48：暂停必须是任务状态，不是「取消 + 重建」的别名；也不能多留一条全局动词路由。
{
  const pauseOp = spec.paths?.['/v1/tasks/{task_id}/pause']?.post;
  const resumeOp = spec.paths?.['/v1/tasks/{task_id}/resume']?.post;
  if (!pauseOp || pauseOp.operationId !== 'task_pause') semantic.push('缺少 POST /v1/tasks/{task_id}/pause（task_pause）');
  if (!resumeOp || resumeOp.operationId !== 'task_resume') semantic.push('缺少 POST /v1/tasks/{task_id}/resume（task_resume）');
  for (const op of [pauseOp, resumeOp]) {
    if (op && approvalOf(op) !== null) semantic.push(`${op.operationId} 不得要求审批：暂停/恢复没有改变已确认参数`);
  }
  const verbRoutes = Object.keys(spec.paths ?? {}).filter((route) => /\/(pause|resume)$/.test(route) && !route.startsWith('/v1/tasks/{task_id}/'));
  if (verbRoutes.length) semantic.push(`出现并行的暂停/恢复动词路由（只允许任务资源子路径）：${verbRoutes.join(', ')}`);
}

// 2.3b GH-85：submitTask(move_distance) / ActionEpisode / TaskResult / stop 确认语义
//
// 防的是「schema 看起来对，但语义仍可以伪造」：
//   - 任务入口只接受带 SI 单位的字段（无单位的 distance 必须被拒）；
//   - TaskHandle 只是引用（不能顺手塞 status/progress/goal_achieved）；
//   - lifecycle / goal_achieved / evidence 分账，motion.done 不能推出达成；
//   - 无 id 的串口 stop 写成功不得变成 confirmed。
{
  const schemas = spec.components?.schemas ?? {};
  const schemaOf = (node) =>
    typeof node?.$ref === 'string' ? schemas[node.$ref.split('/').pop()] : node;

  const submit = spec.paths?.['/v1/tasks']?.post;
  if (!submit || submit.operationId !== 'task_submit') {
    semantic.push('缺少 POST /v1/tasks（task_submit）：submitTask(move_distance) 没有入口');
  } else {
    if (submit['x-mcp-exclude'] !== true) {
      semantic.push('task_submit 必须标 x-mcp-exclude: true：不得因 HTTP 路由自动投影成 Codex 工具');
    }
    if (approvalOf(submit) !== null) semantic.push('task_submit 不得要求逐动作审批（ADR-0014/0016）');
    const handle = schemas.TaskHandle;
    if (!handle) semantic.push('缺 TaskHandle schema');
    else {
      if (handle.additionalProperties !== false) semantic.push('TaskHandle 必须 additionalProperties: false');
      if (JSON.stringify([...(handle.required ?? [])].sort()) !== JSON.stringify(['task_id'])) {
        semantic.push(`TaskHandle 只能 required: [task_id]，实际 ${JSON.stringify(handle.required)}`);
      }
      if (JSON.stringify(Object.keys(handle.properties ?? {})) !== JSON.stringify(['task_id'])) {
        semantic.push('TaskHandle 只能是 task_id 引用，不得携带 status/进度/达成结论');
      }
    }
    const okSchema = schemaOf(submit.responses?.['200']?.content?.['application/json']?.schema);
    if (okSchema !== schemas.TaskHandle) {
      semantic.push('task_submit 的 200 响应必须是 TaskHandle（受理 ≠ 运动开始/到位）');
    }
  }

  // TaskFeedback 是任务事件/查询共用的最小投影，不是 TaskResult：
  // 它只能报生命周期状态与进度，不能携带达成结论或证据等级。
  const feedback = schemas.TaskFeedback;
  if (!feedback) {
    semantic.push('缺 TaskFeedback schema（任务事件投影没有机器可读边界）');
  } else {
    if (feedback.additionalProperties !== false) {
      semantic.push('TaskFeedback 必须 additionalProperties: false');
    }
    // GH-86：受理即创建 ActionEpisode，反馈必须能关联回动作回合。
    const want = ['episode_id', 'progress', 'state', 'task_id'];
    const have = [...(feedback.required ?? [])].sort();
    if (JSON.stringify(have) !== JSON.stringify(want)) {
      semantic.push(`TaskFeedback.required 必须精确是 ${want.join('/')}，实际 ${JSON.stringify(have)}`);
    }
    if (!('episode_id' in (feedback.properties ?? {}))) {
      semantic.push('TaskFeedback 必须声明 episode_id（任务事件要关联 ActionEpisode）');
    }
    for (const banned of ['goal_achieved', 'evidence', 'lifecycle', 'result']) {
      if (banned in (feedback.properties ?? {})) {
        semantic.push(`TaskFeedback 不得携带 ${banned}（达成结论/证据只在 TaskResult）`);
      }
    }
    if (schemaOf(feedback.properties?.state) !== schemas.TaskState) {
      semantic.push('TaskFeedback.state 必须引用 TaskState，而不是 TaskResult.lifecycle');
    }
  }

  const req = schemas.TaskSubmitRequest;
  if (!req?.oneOf?.length) {
    semantic.push('TaskSubmitRequest 必须按 action 变体（oneOf）声明');
  } else {
    const variants = req.oneOf.map(schemaOf).filter(Boolean);
    const move = variants.find((v) => v?.properties?.action?.enum?.includes('move_distance'));
    if (!move) {
      semantic.push('TaskSubmitRequest 缺 move_distance 变体');
    } else {
      if (move.additionalProperties !== false) {
        semantic.push('MoveDistanceRequest 必须 additionalProperties: false（否则无单位 distance 可混入）');
      }
      for (const field of ['action', 'distance_m']) {
        if (!(move.required ?? []).includes(field)) semantic.push(`MoveDistanceRequest 必须 required ${field}`);
      }
      if ('distance' in (move.properties ?? {})) {
        semantic.push('MoveDistanceRequest 不得声明无单位的 distance；只允许 distance_m');
      }
      const d = move.properties?.distance_m ?? {};
      const s = move.properties?.speed_mps ?? {};
      if (d['x-unit'] !== 'm') semantic.push('distance_m 必须声明 x-unit: m');
      if (s['x-unit'] !== 'm/s') semantic.push('speed_mps 必须声明 x-unit: m/s');
      if ((move['x-units'] ?? {}).distance_m !== 'm' || (move['x-units'] ?? {}).speed_mps !== 'm/s') {
        semantic.push('MoveDistanceRequest.x-units 必须声明 distance_m=m / speed_mps=m/s');
      }
      if (d['x-nonzero'] !== true) {
        semantic.push('distance_m 必须用 x-nonzero 声明「不得为 0」');
      }
      // 量程与缺省速度没有一手依据前不得冻结进机器可读契约（review on #85）：
      // 只保留单位、有符号与非零；上下限与默认值由 #87 Runtime Guard 决定。
      for (const key of ['minimum', 'maximum', 'x-min-abs', 'default']) {
        if (key in d) {
          semantic.push(`distance_m 不得声明未经定案的 ${key}；量程/缺省值留给 #87 Runtime Guard`);
        }
      }
      // OAS 3.0 不接受数值型 exclusiveMinimum；布尔写法又会让本仓库的
      // draft-07 meta-schema 判文档无效。严格 >0 用 x-positive 显式声明，
      // 由契约测试、handler 与 #87 Runtime Guard 执行。
      if (s['x-positive'] !== true) {
        semantic.push('speed_mps 必须用 x-positive: true 声明速度大小 > 0');
      }
      if ('exclusiveMinimum' in s) {
        semantic.push('speed_mps 不得使用 exclusiveMinimum：数值写法违反 OAS 3.0，布尔写法会让本仓库 AJV 判文档无效');
      }
      if (s.minimum !== 0) {
        semantic.push('speed_mps 必须声明 minimum: 0（实例校验先拒绝负数），严格 >0 由 x-positive 执行');
      }
      for (const key of ['maximum', 'default']) {
        if (key in s) {
          semantic.push(`speed_mps 不得声明未经定案的 ${key}；上限/缺省值留给 #87 Runtime Guard`);
        }
      }
      if (!('default' in s) && move['x-default-policy']?.speed_mps !== 'deferred_to_runtime_guard') {
        semantic.push(
          'speed_mps 可省略且没有默认值时，必须声明 x-default-policy.speed_mps=deferred_to_runtime_guard（缺省值由 #87 决定）',
        );
      }
    }
  }

  // CalibrationUpdate 的 steps_per_m / wheelbase_mm 也是严格 > 0：同一套扩展，
  // 避免「只改 GH-85 字段、全局门禁静默放过旧字段」。
  const calib = schemas.CalibrationUpdate;
  if (!calib) {
    semantic.push('缺 CalibrationUpdate schema');
  } else {
    for (const field of ['steps_per_m', 'wheelbase_mm']) {
      const f = calib.properties?.[field] ?? {};
      if (f['x-positive'] !== true) semantic.push(`CalibrationUpdate.${field} 必须用 x-positive: true 声明 > 0`);
      if ('exclusiveMinimum' in f) {
        semantic.push(`CalibrationUpdate.${field} 不得使用 exclusiveMinimum（OAS 3.0 合规）`);
      }
      if (f.minimum !== 0) semantic.push(`CalibrationUpdate.${field} 必须声明 minimum: 0`);
    }
  }

  const result = schemas.TaskResult;
  const lifecycle = schemas.TaskLifecycle?.enum ?? [];
  const evidence = schemas.CompletionEvidence?.enum ?? [];
  if (!result) {
    semantic.push('缺 TaskResult schema（lifecycle / goal_achieved / evidence 无处表达）');
  } else {
    for (const field of ['lifecycle', 'goal_achieved', 'evidence']) {
      if (!(result.required ?? []).includes(field)) semantic.push(`TaskResult 必须 required ${field}`);
    }
    if (schemaOf(result.properties?.lifecycle) !== schemas.TaskLifecycle) {
      semantic.push('TaskResult.lifecycle 必须引用 TaskLifecycle');
    }
    if (schemaOf(result.properties?.evidence) !== schemas.CompletionEvidence) {
      semantic.push('TaskResult.evidence 必须引用 CompletionEvidence');
    }
    if (result.properties?.goal_achieved?.type !== 'boolean' || result.properties?.goal_achieved?.nullable !== true) {
      semantic.push('TaskResult.goal_achieved 必须是可为 null 的 boolean（未知 ≠ false）');
    }
    const policy = result['x-task-result-policy'];
    if (!policy) {
      semantic.push('TaskResult 缺 x-task-result-policy：lifecycle/goal_achieved/evidence 的对应关系必须机器可读');
    } else {
      const want = [
        'non_null_goal_achieved_requires_sensor_verified',
        'non_completed_lifecycle_requires_goal_achieved_null',
        'board_reported_is_not_goal_achieved',
      ];
      if (JSON.stringify(policy.invariants) !== JSON.stringify(want)) {
        semantic.push(`TaskResult.x-task-result-policy.invariants 必须精确是 ${want.join(', ')}`);
      }
      if (policy.goal_achieved_non_null_requires?.evidence !== 'sensor_verified') {
        semantic.push('goal_achieved 非 null（true 或 false）只能由 sensor_verified 支撑');
      }
      const nullFor = policy.goal_achieved_must_be_null_for ?? [];
      if (nullFor.includes('completed')) semantic.push('completed 结果不应被强制 goal_achieved=null（可达成也可未知）');
      for (const l of nullFor) {
        if (!lifecycle.includes(l)) semantic.push(`policy.goal_achieved_must_be_null_for 含未知 lifecycle ${l}`);
      }
      if (JSON.stringify(policy.evidence_order) !== JSON.stringify(['unknown', 'board_reported', 'sensor_verified'])) {
        semantic.push('evidence_order 必须是 unknown < board_reported < sensor_verified');
      }
      if (policy.motion_done_implies?.goal_achieved !== null) {
        semantic.push('motion_done_implies.goal_achieved 必须是 null：motion.done 不能推出目标达成');
      }
      if (policy.motion_done_implies?.evidence !== 'board_reported') {
        semantic.push('motion_done_implies.evidence 必须是 board_reported');
      }
      if (policy.motion_done_implies?.lifecycle !== 'completed') {
        semantic.push('motion_done_implies.lifecycle 必须是 completed（动作/任务结束 ≠ 到位）');
      }
      if (JSON.stringify(policy.motion_done_implies?.applies_when_state_in) !== JSON.stringify(['running'])) {
        semantic.push('motion_done_implies 只能收尾 running 的任务；paused/终态不得被 motion.done 改成完成');
      }
      const arbitration = policy.terminal_arbitration;
      if (arbitration?.rule !== 'first_terminal_wins') {
        semantic.push('TaskResult 策略必须声明 terminal_arbitration.rule=first_terminal_wins');
      }
      if (JSON.stringify(arbitration?.terminal_states) !== JSON.stringify(['completed', 'failed', 'cancelled'])) {
        semantic.push('terminal_arbitration.terminal_states 必须是 completed/failed/cancelled');
      }
      for (const key of ['late_motion_done', 'late_motion_aborted']) {
        if (arbitration?.[key] !== 'ignored') {
          semantic.push(`terminal_arbitration.${key} 必须是 ignored：晚到的 motion.* 不得改写终态`);
        }
      }
      // cancelled 状态的生命周期结论必须机器可读：安全停止 → interrupted，
      // 普通取消 → cancelled。实现不得各自写死这套映射。
      const cancelledLifecycle = policy.cancelled_state_lifecycle;
      if (!cancelledLifecycle) {
        semantic.push('TaskResult 策略缺 cancelled_state_lifecycle：安全停止的 interrupted 结论无法机器表达');
      } else {
        if (cancelledLifecycle.default !== 'cancelled') {
          semantic.push('cancelled_state_lifecycle.default 必须是 cancelled');
        }
        const interrupted = cancelledLifecycle.interrupted_reasons ?? [];
        const plain = cancelledLifecycle.cancelled_reasons ?? [];
        for (const l of interrupted) {
          if (!lifecycle.includes('interrupted')) semantic.push(`cancelled_state_lifecycle 引用未知 lifecycle ${l}`);
        }
        const overlap = interrupted.filter((r) => plain.includes(r));
        if (overlap.length) {
          semantic.push(`cancelled_state_lifecycle 的原因不能同时出现两次：${overlap.join(', ')}`);
        }
        // #85 D5.2：动作中止的 stop/board_abort 已经是 interrupted 结论，必须同一张表覆盖。
        for (const r of ['stop', 'board_abort']) {
          if (!interrupted.includes(r)) semantic.push(`cancelled_state_lifecycle.interrupted_reasons 必须含 ${r}`);
        }
        // 每个 interrupted 原因类别至少要有一个具体 reason，否则类别只是装饰。
        for (const cause of policy.interrupted_causes ?? []) {
          if (typeof cause !== 'string') semantic.push(`interrupted_causes 含非字符串 ${String(cause)}`);
        }
      }
      // task.failed / task.cancelled 的 reason 是契约稳定码：映射目标必须落在
      // events.json 登记的枚举里，原始内部原因不得直接写进事件。
      const mapping = policy.event_reason_mapping;
      if (!mapping) {
        semantic.push('TaskResult 策略缺 event_reason_mapping：task.* 事件的 reason 映射无法机器校验');
      } else {
        for (const state of ['failed', 'cancelled']) {
          const ev = (events.events ?? []).find((e) => e.type === `task.${state}`);
          const allowed = ev?.payload?.reason?.enum ?? [];
          if (!allowed.length) {
            semantic.push(`events.json 的 task.${state}.reason 缺枚举`);
            continue;
          }
          const table = mapping[state] ?? {};
          for (const [source, target] of Object.entries(table.map ?? {})) {
            if (!allowed.includes(target)) {
              semantic.push(`event_reason_mapping.${state}.${source} → ${target} 不在 task.${state}.reason 枚举`);
            }
          }
          if (!allowed.includes(table.fallback)) {
            semantic.push(`event_reason_mapping.${state}.fallback=${table.fallback} 不在 task.${state}.reason 枚举`);
          }
        }
      }
    }
  }
  for (const l of ['accepted', 'running', 'paused']) {
    if (lifecycle.includes(l)) semantic.push(`TaskLifecycle 不得包含非终态 ${l}`);
  }
  if (!['unknown', 'board_reported', 'sensor_verified'].every((e) => evidence.includes(e))) {
    semantic.push('CompletionEvidence 必须包含 unknown / board_reported / sensor_verified');
  }
  const episode = schemas.ActionEpisode;
  if (!episode) {
    semantic.push('缺 ActionEpisode schema');
  } else {
    if (!['episode_id', 'task_id', 'action', 'started_at'].every((f) => (episode.required ?? []).includes(f))) {
      semantic.push('ActionEpisode 必须 required episode_id/task_id/action/started_at');
    }
    if ('goal_achieved' in (episode.properties ?? {})) {
      semantic.push('ActionEpisode 不得携带 goal_achieved（达成结论只在 TaskResult）');
    }
    const outcome = episode.properties?.outcome;
    if (outcome?.nullable !== true) {
      semantic.push('ActionEpisode.outcome 必须可为 null（回合未结束）');
    }
    if (JSON.stringify(outcome?.enum) !== JSON.stringify(['completed', 'failed', 'cancelled', 'interrupted', null])) {
      semantic.push('ActionEpisode.outcome 必须精确是 completed/failed/cancelled/interrupted + null（open 回合）');
    }
    if (episode.properties?.finished_at?.nullable !== true) {
      semantic.push('ActionEpisode.finished_at 必须可为 null（回合未结束）');
    }
  }
  for (const field of ['episode', 'result']) {
    if (!(field in (schemas.Task?.properties ?? {}))) semantic.push(`Task 投影缺可选字段 ${field}`);
  }

  const eventOf = (type) => (events.events ?? []).find((e) => e.type === type);
  const done = eventOf('motion.done');
  const aborted = eventOf('motion.aborted');
  for (const [name, ev] of [['motion.done', done], ['motion.aborted', aborted]]) {
    if (!ev) {
      semantic.push(`events.json 缺 ${name}`);
      continue;
    }
    if ('goal_achieved' in (ev.payload ?? {})) {
      semantic.push(`${name} 不得携带 goal_achieved：动作结束不是目标达成`);
    }
    for (const field of ['task_id', 'episode_id', 'action', 'evidence']) {
      if (ev.payload?.[field]?.required !== true) {
        semantic.push(`${name}.${field} 必须必填（事件必须能关联 ActionEpisode）`);
      }
    }
  }
  if (done && JSON.stringify(done.payload?.evidence?.enum) !== JSON.stringify(['board_reported'])) {
    semantic.push('motion.done.evidence 只能是 board_reported（板侧报告 ≠ 传感器验证）');
  }
  if (aborted?.payload?.evidence?.enum?.includes('sensor_verified')) {
    semantic.push('motion.aborted.evidence 不得声明 sensor_verified（中止不产生完成证据）');
  }
  for (const ev of events.events ?? []) {
    if (/^task\./.test(ev.type) && 'goal_achieved' in (ev.payload ?? {})) {
      semantic.push(`${ev.type} 不得携带 goal_achieved：任务事件只报生命周期`);
    }
  }

  const stop = events.stop_confirmation;
  if (!stop) {
    semantic.push('events.json 缺 stop_confirmation：无 id 的串口 stop 确认语义必须机器可读');
  } else {
    const states = stop.states ?? [];
    if (JSON.stringify(states) !== JSON.stringify(['requested', 'confirmed', 'unknown'])) {
      semantic.push(`stop_confirmation.states 必须是 requested/confirmed/unknown，实际 ${JSON.stringify(states)}`);
    }
    if (stop.confirmed_requires !== 'board_stop_reply_with_matching_request_id') {
      semantic.push('stop_confirmation.confirmed_requires 必须是带匹配 request id 的板侧应答');
    }
    if (stop.write_success_is !== 'requested') {
      semantic.push('stop_confirmation.write_success_is 必须是 requested：写成功不是板侧确认');
    }
    if (stop.unaddressed_stop?.request_has_id !== false || stop.unaddressed_stop?.max_state !== 'unknown') {
      semantic.push('无 id 的 stop 必须声明 request_has_id=false 且上限 max_state=unknown');
    }
    if (stop.unaddressed_stop?.allowed_states?.includes('confirmed')) {
      semantic.push('无 id 的 stop 不得把 confirmed 列为允许状态');
    }
    const declared = eventOf('safety.stop_requested')?.payload?.state?.enum ?? [];
    if (JSON.stringify(declared) !== JSON.stringify(states)) {
      semantic.push(`safety.stop_requested.state 枚举与 stop_confirmation.states 不一致：${JSON.stringify(declared)}`);
    }
    const stopStates =
      spec.paths?.['/v1/robot/stop']?.post?.responses?.['200']?.content?.['application/json']?.schema
        ?.properties?.state?.enum ?? [];
    if (JSON.stringify(stopStates) !== JSON.stringify(states)) {
      semantic.push(`POST /v1/robot/stop 的 state 枚举与 stop_confirmation.states 不一致：${JSON.stringify(stopStates)}`);
    }
  }

  const mcpPath = path.join(ROOT, 'generated', 'mcp-tools.json');
  if (fs.existsSync(mcpPath)) {
    const names = JSON.parse(fs.readFileSync(mcpPath, 'utf8')).map((t) => t.name);
    if (names.includes('task_submit')) semantic.push('task_submit 未显式进入 curated 面，不得出现在 mcp-tools.json');
    if (names.some((n) => /robot_move|move_distance/.test(n))) {
      semantic.push('mcp-tools.json 出现了直接 robot_move/move_distance 工具（设备原语禁令）');
    }
  }
  for (const item of Object.values(spec.paths ?? {})) {
    for (const method of ['get', 'post', 'put', 'delete', 'patch']) {
      if (item[method]?.operationId === 'robot_move') {
        semantic.push('出现直接 robot_move 操作；只允许语义化 task_submit');
      }
    }
  }
}

// 2.4 servers 只绑回环
for (const s of spec.servers ?? []) {
  if (/0\.0\.0\.0/.test(s.url ?? '')) semantic.push(`servers.url 含 0.0.0.0：${s.url}`);
}

// 2.4b OpenAPI 3.0 的 $ref sibling 限制
// 实测（2026-10-23）：给 `$ref` 加 `nullable` 会让 openapi-backend 判文档无效，
// 之后**所有路由都变成 404**——服务看起来在跑，接口却全不可用。这类错误必须在这里拦住。
function walkRefs(node, path) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    node.forEach((v, i) => walkRefs(v, `${path}[${i}]`));
    return;
  }
  if (typeof node.$ref === 'string') {
    const extra = Object.keys(node).filter((k) => k !== '$ref' && k !== 'description' && k !== 'summary' && !k.startsWith('x-'));
    if (extra.length) {
      semantic.push(`${path} 在 $ref 旁边放了 ${extra.join(', ')}；OpenAPI 3.0 会忽略它们（应内联或用 allOf）`);
    }
  }
  for (const [k, v] of Object.entries(node)) walkRefs(v, `${path}/${k}`);
}
walkRefs(spec, '#');

// 2.4b-2 OAS 3.0 Schema Object 合规
// 实例探针（2.4c）用的 AJV meta-schema 是 draft-07 数值语义，不能证明文档是
// 有效 OAS 3.0。这里独立拒绝数值型 exclusiveMinimum/exclusiveMaximum，并要求
// 布尔写法与 minimum/maximum 成对。CalibrationUpdate 也走同一门禁，没有例外。
for (const msg of oas30ComplianceProblems(spec)) semantic.push(msg);

// 2.4c 用真正的 openapi-backend 校验文档本身
if (!failed) {
  try {
    const { OpenAPIBackend } = await import('openapi-backend');
    const api = new OpenAPIBackend({ definition: spec, validate: true });
    await api.init();
    // validateDefinition 失败时 openapi-backend 只打印错误、不抛异常，路由会静默消失。
    // 用一个合法实例做探针，确保文档真的编译成了可校验的操作。
    const probe = api.validateRequest({
      method: 'POST',
      path: '/v1/tasks',
      headers: {},
      body: { action: 'move_distance', distance_m: 0.3, speed_mps: 0.15 },
    });
    if (!probe.valid) {
      semantic.push(`openapi-backend 无法校验 task_submit 的合法请求：${JSON.stringify(probe.errors)}`);
    }
  } catch (e) {
    semantic.push(`openapi-backend 校验文档失败：${e?.message ?? e}`);
  }
}

// 2.5 审批属性必须显式（物理动作不许靠 Agent 自觉）
//
// 审批声明是对象 `{ params: [...] }`：字段存在即需审批，params 列出必须被用户听见
// 并绑定的参数。旧布尔 true 仍然可被生成器接受（会 warning），但本仓库要求迁完。
const APPROVAL_REQUIRED = ['robot_follow', 'robot_speak', 'robot_calibration_set'];
const approvalWarning = [];
function approvalOf(operation) {
  const raw = operation['x-requires-approval'];
  if (raw === undefined || raw === false) return null;
  return raw;
}
for (const [, item] of Object.entries(spec.paths ?? {})) {
  for (const method of ['post', 'put']) {
    const op = item[method];
    if (!op) continue;
    const approval = approvalOf(op);
    if (approval === true) {
      approvalWarning.push(`${op.operationId} 仍用布尔 x-requires-approval: true；请迁移到 { params: [...] }`);
    }
    if (APPROVAL_REQUIRED.includes(op.operationId) && (approval === null || typeof approval !== 'object')) {
      semantic.push(`${op.operationId} 缺少对象形态的 x-requires-approval: { params: [...] }`);
    }
    if (op.operationId === 'robot_stop' && approval !== null) {
      semantic.push('robot_stop 不应要求审批（安全旁路必须无审批可达）');
    }
  }
}

// 2.6 系统播报是审批链路的组成部分，不是 Agent 能力：
//     - 必须在契约里（不能靠「谁知道内部方法」区分）；
//     - 必须明确免审批；
//     - 必须被排除出 MCP 工具面；工具面总数 17（GH-6 新增 speech_abort，GH-48 新增 task_pause/task_resume）。
{
  const announce = spec.paths?.['/v1/robot/announce']?.post;
  if (!announce) {
    semantic.push('缺少 POST /v1/robot/announce（审批复述的系统播报路径）');
  } else {
    if (announce.operationId !== 'robot_announce') {
      semantic.push(`/v1/robot/announce 的 operationId 必须是 robot_announce，实际 ${announce.operationId}`);
    }
    if (approvalOf(announce) !== null) {
      semantic.push('robot_announce 不得要求审批：它就是审批复述路径，要求审批会递归');
    }
    if (announce['x-mcp-exclude'] !== true) {
      semantic.push('robot_announce 必须标 x-mcp-exclude: true（系统路径不是 Agent 工具）');
    }
  }
  const mcpPath = path.join(ROOT, 'generated', 'mcp-tools.json');
  if (fs.existsSync(mcpPath)) {
    const mcpTools = JSON.parse(fs.readFileSync(mcpPath, 'utf8'));
    const names = mcpTools.map((t) => t.name);
    if (names.includes('robot_announce')) semantic.push('robot_announce 出现在 mcp-tools.json；系统路径不得成为 Agent 工具');
    if (names.length !== 17) semantic.push(`MCP 工具面应为 17 项，实际 ${names.length}`);
    for (const tool of mcpTools) {
      if ('requiresApproval' in tool) {
        semantic.push(`${tool.name} 的生成物仍带 requiresApproval 布尔；只允许 approvalParams`);
      }
      const contractOp = Object.values(spec.paths ?? {})
        .flatMap((item) => ['get', 'post', 'put', 'delete', 'patch'].map((m) => item[m]))
        .find((op) => op?.operationId === tool.name);
      const declared = contractOp ? approvalOf(contractOp) : null;
      if (declared === null) {
        if ('approvalParams' in tool) semantic.push(`${tool.name} 不需要审批却生成了 approvalParams`);
      } else if (typeof declared === 'object') {
        const want = declared.params ?? [];
        const have = tool.approvalParams;
        if (!Array.isArray(have) || JSON.stringify(have) !== JSON.stringify(want)) {
          semantic.push(`${tool.name} 的 approvalParams 与契约不一致：${JSON.stringify(have)} vs ${JSON.stringify(want)}`);
        }
      } else if (declared === true) {
        // 旧布尔形态：生成器必须仍把它投影成 approvalParams: []（迁移期不能丢审批门）。
        if (!Array.isArray(tool.approvalParams) || tool.approvalParams.length !== 0) {
          semantic.push(`${tool.name} 用布尔形态声明审批，生成物必须是 approvalParams: []，实际 ${JSON.stringify(tool.approvalParams)}`);
        }
      }
    }
    const speak = mcpTools.find((t) => t.name === 'robot_speak');
    if (!Array.isArray(speak?.approvalParams) || !speak.approvalParams.includes('text')) {
      semantic.push('robot_speak 的 approvalParams 必须存在且包含 text（播报内容必须被听见并绑定）');
    }
  }
}

// 2.7 审批复述安全词表：单一真值，且契约上限/读法不能与词表各说各话。
{
  const lexPath = path.join(ROOT, 'announce-lexicon.json');
  if (!fs.existsSync(lexPath)) {
    semantic.push('缺少 contracts/announce-lexicon.json（审批复述的唯一词表）');
  } else {
    const lex = JSON.parse(fs.readFileSync(lexPath, 'utf8'));
    const schemas = spec.components?.schemas ?? {};
    const announce = schemas.AnnounceRequest;
    // GH-49 把 AnnounceRequest 改成了按 kind 区分的 oneOf（每种请求的必填字段不同）。
    // 这里同时兼容扁平形态：扁平形态只有一个「变体」，两种形态都按同一组不变量检查。
    // 注意：上面的 openapi-backend 校验会**原地解引用** spec，所以 oneOf 里既可能是
    // `$ref`，也可能已经是展开后的对象；两种都要认。
    const resolveVariant = (variant) =>
      typeof variant?.$ref === 'string' ? schemas[variant.$ref.split('/').pop()] : variant;
    const announceVariants = announce?.oneOf
      ? announce.oneOf.map(resolveVariant).filter(Boolean)
      : [announce].filter(Boolean);
    const approvalKinds = ['approval_repeat', 'approval_unheard'];
    const approvalViews = announceVariants.filter((v) =>
      approvalKinds.some((k) => v?.properties?.kind?.enum?.includes(k)),
    );
    const seenKinds = new Set(announceVariants.flatMap((v) => v?.properties?.kind?.enum ?? []));
    if (approvalViews.length === 0) {
      semantic.push('AnnounceRequest 里找不到审批播报（approval_repeat / approval_unheard）');
    }
    for (const view of approvalViews) {
      if (view?.['x-announce-lexicon'] !== 'announce-lexicon.json') {
        semantic.push('审批播报请求必须标 x-announce-lexicon: announce-lexicon.json');
      }
      const summary = view?.properties?.args_summary;
      if (summary?.maxLength !== lex.args_summary?.max_chars) {
        semantic.push(
          `审批播报 args_summary.maxLength=${summary?.maxLength} 与词表 max_chars=${lex.args_summary?.max_chars} 不一致`,
        );
      }
    }
    for (const allowed of approvalKinds) {
      if (!seenKinds.has(allowed)) {
        semantic.push(`AnnounceRequest.kind 枚举缺 ${allowed}`);
      }
    }
    if (!Number.isInteger(lex.repeat?.max_attempts) || lex.repeat.max_attempts <= 0) {
      semantic.push('announce-lexicon.json 的 repeat.max_attempts 必须是正整数');
    }
    const toolsPath = path.join(ROOT, 'generated', 'mcp-tools.json');
    if (fs.existsSync(toolsPath)) {
      const mcpTools = JSON.parse(fs.readFileSync(toolsPath, 'utf8'));
      for (const tool of mcpTools) {
        for (const param of tool.approvalParams ?? []) {
          if (!lex.fields?.[param]) {
            semantic.push(`审批字段 ${tool.name}.${param} 在 announce-lexicon.json 里没有读法`);
          }
        }
      }
    }
    for (const [name, rel] of Object.entries(lex.implementations ?? {})) {
      if (!fs.existsSync(path.join(ROOT, '..', rel))) {
        semantic.push(`announce-lexicon.json 声明的 ${name} 实现不存在：${rel}`);
      }
    }
  }
}

// ---------------------------------------------------------------- 3. agentd 契约（ADR-0007 双契约门禁）
// agentd 的契约与生成物独立维护。这里只做「生成物一致 + 三条硬约束」，
// 不复用 robotd 的断言：两边的安全模型不同（agentd 没有模型工具面，反而有审批写入口禁令）。
// agentd 已独立成目录：契约在 <repo>/agentd/contracts/，不在 contracts/agentd/。
// ROOT 是 contracts/，所以只需向上一级到仓库根。
// 若这里指错，existsSync 判假会让整段 agentd 门禁**静默跳过**——门禁看起来通过，实际没跑。
const AGENTD_DIR = path.join(ROOT, '..', 'agentd', 'contracts');
if (!fs.existsSync(path.join(AGENTD_DIR, 'openapi.yaml'))) {
  semantic.push(`找不到 agentd 契约 ${AGENTD_DIR}/openapi.yaml；agentd 门禁不能跳过`);
}
const AGENTD_GEN = path.join(AGENTD_DIR, 'generated');
if (fs.existsSync(path.join(AGENTD_DIR, 'openapi.yaml'))) {
  const AGENTD_TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'agentd-contract-check-'));
  const agentdGen = spawnSync(process.execPath, [path.join(ROOT, 'tools', 'generate-agentd.mjs')], {
    env: { ...process.env, AGENTD_OUT_DIR: AGENTD_TMP },
    encoding: 'utf8',
  });
  if (agentdGen.status !== 0) {
    console.error(agentdGen.stderr || agentdGen.stdout);
    semantic.push('agentd 契约生成失败（见上方输出）');
  } else {
    for (const file of ['openapi.json', 'api-endpoints.json', 'events.json', 'agentd-types.ts']) {
      const want = fs.readFileSync(path.join(AGENTD_TMP, file), 'utf8');
      const target = path.join(AGENTD_GEN, file);
      if (!fs.existsSync(target)) {
        semantic.push(`agentd/generated/${file} 不存在；先跑 npm run contract:agentd`);
      } else if (fs.readFileSync(target, 'utf8') !== want) {
        semantic.push(`agentd/generated/${file} 与手工编辑的契约不一致；先跑 npm run contract:agentd`);
      }
    }
  }
  fs.rmSync(AGENTD_TMP, { recursive: true, force: true });

  const aSpec = parse(fs.readFileSync(path.join(AGENTD_DIR, 'openapi.yaml'), 'utf8'));
  const aEvents = JSON.parse(fs.readFileSync(path.join(AGENTD_DIR, 'events.json'), 'utf8'));

  // 3.1 面板面不得出现审批写入口：正常界面没有「批准」按钮
  for (const [route, item] of Object.entries(aSpec.paths ?? {})) {
    const isApproval = route.startsWith('/api/approvals');
    for (const method of ['post', 'put', 'delete', 'patch']) {
      if (isApproval && item[method]) {
        semantic.push(`agentd 契约里 ${method.toUpperCase()} ${route} 是审批写入口；正常界面不允许批准`);
      }
    }
  }

  // 3.2 agentd 端点不得进入 robotd 的 MCP 工具面（两套生成物互不串门）
  const mcpTools = JSON.parse(fs.readFileSync(path.join(ROOT, 'generated', 'mcp-tools.json'), 'utf8'));
  const mcpNames = new Set(mcpTools.map((t) => t.name));
  for (const item of Object.values(aSpec.paths ?? {})) {
    for (const method of ['get', 'post', 'put', 'delete']) {
      const op = item[method];
      if (op?.operationId && mcpNames.has(op.operationId)) {
        semantic.push(`agentd 端点 ${op.operationId} 出现在 robotd 工具面里；面板面不得投影为模型工具`);
      }
    }
  }

  // 3.3 agentd 事件必须全部带确定性可读模板（模型离线也能读懂历史）
  for (const ev of aEvents.events ?? []) {
    if (!ev.title || !ev.summary) semantic.push(`agentd events.json: ${ev.type} 缺可读模板（title/summary）`);
    if (!['info', 'warning', 'error'].includes(ev.severity)) {
      semantic.push(`agentd events.json: ${ev.type} severity 不合法`);
    }
  }

  // 3.3b 人物事件是「观测事实」，且 person.moved 的频率上限必须写在契约里。
  // 上限只写在实现注释里等于没有契约：换一个发布端就没人执行了。
  {
    for (const type of ['person.appeared', 'person.moved', 'person.lost']) {
      if (!(aEvents.events ?? []).some((ev) => ev.type === type)) {
        semantic.push(`agentd events.json 缺 ${type}：tag=target_track_id 没有生产者`);
      }
    }
    const moved = (aEvents.events ?? []).find((ev) => ev.type === 'person.moved');
    const rate = moved?.rate_limit;
    if (!rate || typeof rate.max_hz !== 'number' || !(rate.max_hz > 0) || rate.max_hz > 5) {
      semantic.push('person.moved 必须在契约里声明 rate_limit.max_hz ∈ (0, 5]（降频是契约，不是实现注释）');
    } else if (typeof rate.key_field !== 'string' || !(rate.key_field in (moved.payload ?? {}))) {
      semantic.push('person.moved.rate_limit.key_field 必须指向 payload 字段（按 track 分别限流）');
    }
    // 身份判断不属于本条：名字一旦是 identified/recognized，下游会把它当成「这是谁」。
    for (const ev of aEvents.events ?? []) {
      if (/^person\.(identified|recognized|bound)$/.test(ev.type)) {
        semantic.push(`${ev.type} 是身份/绑定判断，不属于人物观测事实面`);
      }
    }
    // 事件族不得进入模型工具面：模型不该有「读事件流」的工具。
    const toolsText = fs.readFileSync(path.join(ROOT, 'generated', 'mcp-tools.json'), 'utf8');
    for (const type of ['person.appeared', 'person.moved', 'person.lost']) {
      if (toolsText.includes(type)) semantic.push(`${type} 出现在 mcp-tools.json；事件不是模型工具`);
    }
  }

  // 3.4 只绑回环
  for (const s of aSpec.servers ?? []) {
    if (!/127\.0\.0\.1|localhost|\[::1\]/.test(s.url ?? '')) {
      semantic.push(`agentd servers.url 必须回环：${s.url}`);
    }
  }

  // 3.5 实现类型必须跟生成物绑定（第三道门禁：tsc）
  //
  // 上方 3.1 只证明「生成物 == 契约」，证明不了「实现 == 契约」：
  // 实现里的类型若是一份手抄的镜像，契约加了字段它不会红。
  // 所以响应体里由实现构造的类型必须从 `components['schemas'][...]` 派生，由 tsc 来守。
  // 这里只负责确认这些绑定关系还活着——被删掉退回手写接口时给出明确提示，
  // 而不是等某天字段静默漂移。
  //
  // 注意：这里**不跑 tsc**。tsc 慢，且需要 agentd/node_modules；它由
  // `npm --prefix agentd test`（typecheck 是第一步）负责。契约门禁只验绑定存在。
  //
  // AUTHORS 覆盖的是「实现自己构造、直接进入响应体」的那几个。其余服务端内部行
  // （*Row、*Options 等）不进来——它们不对应任何 schema，硬绑反而是噪声。
  for (const a of AGENTD_TYPE_AUTHORS) {
    const srcPath = path.join(ROOT, '..', 'agentd', 'src', 'agentd', a.file);
    if (!fs.existsSync(srcPath)) {
      semantic.push(`找不到 ${srcPath}；agentd 类型绑定门禁不能跳过`);
      continue;
    }
    const src = fs.readFileSync(srcPath, 'utf8');
    // 允许 `Required<...>` / `Nullable<...>` 包裹，但名字与 schema 名必须对上
    const decl = new RegExp(
      `export type ${a.name}\\s*=\\s*[^;=]*components\\['schemas'\\]\\['${a.schema}'\\]`,
    );
    if (!decl.test(src)) {
      semantic.push(
        `agentd ${a.file} 的 ${a.name} 不再从 components['schemas']['${a.schema}'] 派生；` +
          '契约门禁失去第二道守卫（实现 == 契约），请恢复派生或改由 tsc 门禁覆盖',
      );
    }
  }

  // 派生必须靠 import 撑住，否则 `components` 是 any，正则能过而 tsc 白检
  const overviewPath = path.join(ROOT, '..', 'agentd', 'src', 'agentd', 'overview.ts');
  if (fs.existsSync(overviewPath)) {
    const overviewSrc = fs.readFileSync(overviewPath, 'utf8');
    if (!/from '\.\.\/\.\.\/contracts\/generated\/agentd-types\.ts'/.test(overviewSrc)) {
      semantic.push('agentd overview.ts 没有从 contracts/generated/agentd-types.ts 导入 components；绑定会退化成手抄');
    }
  }
}

for (const msg of semantic) console.error(`FAIL ${msg}`);
for (const msg of approvalWarning) console.error(`WARN ${msg}`);
if (semantic.length) failed = true;

if (failed) process.exit(1);
console.log(
  `OK contract toolchain 校验通过（robotd ${files.length} 个生成物 + agentd 生成物 + 双契约语义断言 + agentd 类型派生链 ${AGENTD_TYPE_AUTHORS.length} 项）`,
);
