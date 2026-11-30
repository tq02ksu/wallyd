// GH-85 契约实例测试：submitTask(move_distance) / ActionEpisode / TaskResult /
// motion.done / stop 确认语义。
//
// 与 `check.mjs` 的分工：check.mjs 断言「契约本身写得对」（schema、枚举、策略名字），
// 本文件用 openapi-backend 真正**校验实例**，再用契约里的策略拒掉伪造的物理完成。
// 只读契约与生成物，不建 HTTP 服务，离线可跑。
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { OpenAPIBackend } from 'openapi-backend';
import { parse } from 'yaml';
import { numericExtensionProblems, oas30ComplianceProblems } from './oas30.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const spec = parse(fs.readFileSync(path.join(ROOT, 'openapi.yaml'), 'utf8'));
const events = JSON.parse(fs.readFileSync(path.join(ROOT, 'events.json'), 'utf8'));

const api = new OpenAPIBackend({ definition: spec, validate: true });
await api.init();

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`  ok   ${name}`);
  } catch (e) {
    failed += 1;
    console.log(`  FAIL ${name}`, e.message);
  }
}

const submitBody = (body) => api.validateRequest({ method: 'POST', path: '/v1/tasks', headers: {}, body });
const submitResponse = (body) => api.validateResponse(body, 'task_submit', 200);
const taskProjection = (result) => ({
  task_id: 't-1',
  capability: 'task_submit',
  state: 'completed',
  progress: 1,
  started_at: 1_700_000_000_000,
  cancelable: false,
  result,
});
const runningTask = (extra = {}) => ({
  task_id: 't-1',
  capability: 'task_submit',
  state: 'running',
  progress: 0.4,
  started_at: 1_700_000_000_000,
  cancelable: true,
  exclusivity: 'motion',
  ...extra,
});
const taskResponse = (body) => api.validateResponse(body, 'task_get', 200);

// 契约为 OAS 3.0 表达不了的数值约束提供可执行解释：distance_m 的 x-nonzero 与
// speed_mps 的 x-positive。执行逻辑在 oas30.mjs，check.mjs 与本文件共用一份。
function moveExtensionProblems(body) {
  const schema = spec.components.schemas.MoveDistanceRequest;
  const problems = [];
  if ('distance_m' in body) {
    problems.push(...numericExtensionProblems(schema.properties.distance_m, body.distance_m, 'distance_m'));
  }
  if ('speed_mps' in body) {
    problems.push(...numericExtensionProblems(schema.properties.speed_mps, body.speed_mps, 'speed_mps'));
  }
  return problems;
}

// 执行 TaskResult.x-task-result-policy 里命名的三条 invariant。
function resultPolicyProblems(result) {
  const policy = spec.components.schemas.TaskResult['x-task-result-policy'];
  const problems = [];
  for (const invariant of policy.invariants) {
    if (invariant === 'non_null_goal_achieved_requires_sensor_verified') {
      if (result.goal_achieved !== null && result.evidence !== policy.goal_achieved_non_null_requires.evidence) {
        problems.push('goal_achieved 非 null 但没有 sensor_verified 证据');
      }
    } else if (invariant === 'non_completed_lifecycle_requires_goal_achieved_null') {
      if (policy.goal_achieved_must_be_null_for.includes(result.lifecycle) && result.goal_achieved !== null) {
        problems.push(`${result.lifecycle} 的 goal_achieved 必须是 null`);
      }
    } else if (invariant === 'board_reported_is_not_goal_achieved') {
      if (result.evidence === 'board_reported' && result.goal_achieved === true) {
        problems.push('board_reported 不能支撑 goal_achieved=true');
      }
    } else {
      problems.push(`未知 invariant ${invariant}（测试没有实现它）`);
    }
  }
  return problems;
}

// 事件 payload 的严格校验：未声明字段也拒绝（motion/task 事件不允许夹带 goal_achieved）。
function payloadProblems(payloadSpec, payload) {
  const problems = [];
  for (const key of Object.keys(payload)) {
    if (!(key in payloadSpec)) problems.push(`未声明字段 ${key}`);
  }
  for (const [field, def] of Object.entries(payloadSpec)) {
    const value = payload[field];
    if (value === undefined) {
      if (def.required === true) problems.push(`${field} 必填但缺失`);
      continue;
    }
    if (def.type === 'string' && typeof value !== 'string') problems.push(`${field} 必须是 string`);
    if (def.type === 'integer' && !Number.isInteger(value)) problems.push(`${field} 必须是 integer`);
    if (def.type === 'number' && (typeof value !== 'number' || !Number.isFinite(value))) {
      problems.push(`${field} 必须是 number`);
    }
    if (Array.isArray(def.enum) && !def.enum.includes(value)) {
      problems.push(`${field}=${String(value)} 不在枚举 ${JSON.stringify(def.enum)}`);
    }
  }
  return problems;
}

// TaskFeedback 没有独立路由（它是 task.* 事件与查询快照共用的最小投影），
// openapi-backend 只能按 operation 校验响应；这里按契约 schema 自己的
// required / additionalProperties / enum 做实例检查，不另抄一份字段表。
function feedbackProblems(payload) {
  const schema = spec.components.schemas.TaskFeedback;
  const states = spec.components.schemas.TaskState.enum;
  const problems = [];
  if (schema.additionalProperties === false) {
    for (const key of Object.keys(payload)) {
      if (!(key in (schema.properties ?? {}))) problems.push(`未声明字段 ${key}`);
    }
  }
  for (const field of schema.required ?? []) {
    if (!(field in payload)) problems.push(`${field} 必填但缺失`);
  }
  if (payload.state !== undefined && !states.includes(payload.state)) {
    problems.push(`state=${String(payload.state)} 不是 TaskState`);
  }
  if (
    payload.progress !== undefined &&
    (typeof payload.progress !== 'number' || payload.progress < 0 || payload.progress > 1)
  ) {
    problems.push('progress 必须在 0..1');
  }
  return problems;
}

const eventOf = (type) => events.events.find((e) => e.type === type);

console.log('— OAS 3.0 Schema Object 合规（数值型 exclusiveMinimum 不是有效 3.0）');
check('源契约通过合规门禁', () => {
  const problems = oas30ComplianceProblems(spec);
  if (problems.length) throw new Error(problems.join('; '));
});
check('门禁拒绝数值型 exclusiveMinimum（openapi-backend 实例探针不能替代）', () => {
  const mutated = structuredClone(spec);
  mutated.components.schemas.MoveDistanceRequest.properties.speed_mps.exclusiveMinimum = 0;
  const problems = oas30ComplianceProblems(mutated);
  if (!problems.some((p) => p.includes('exclusiveMinimum') && p.includes('boolean'))) {
    throw new Error(problems.length ? problems.join('; ') : 'numeric exclusiveMinimum accepted');
  }
});
check('门禁拒绝缺 minimum 的布尔 exclusiveMinimum', () => {
  const mutated = structuredClone(spec);
  const s = mutated.components.schemas.MoveDistanceRequest.properties.speed_mps;
  delete s.minimum;
  delete s['x-positive'];
  s.exclusiveMinimum = true;
  const problems = oas30ComplianceProblems(mutated);
  if (!problems.some((p) => p.includes('minimum') && p.includes('成对'))) {
    throw new Error(problems.length ? problems.join('; ') : 'unpaired boolean exclusiveMinimum accepted');
  }
});
check('门禁接受 OAS 3.0 的成对布尔写法', () => {
  const mutated = structuredClone(spec);
  const s = mutated.components.schemas.MoveDistanceRequest.properties.speed_mps;
  delete s['x-positive'];
  s.exclusiveMinimum = true; // minimum: 0 仍在
  const problems = oas30ComplianceProblems(mutated);
  if (problems.length) throw new Error(problems.join('; '));
});
check('CalibrationUpdate 走同一门禁，没有静默例外', () => {
  const calib = spec.components.schemas.CalibrationUpdate.properties;
  for (const field of ['steps_per_m', 'wheelbase_mm']) {
    if ('exclusiveMinimum' in calib[field]) throw new Error(`CalibrationUpdate.${field} 仍有数值型 exclusiveMinimum`);
    if (calib[field]['x-positive'] !== true) throw new Error(`CalibrationUpdate.${field} 缺 x-positive`);
  }
  const mutated = structuredClone(spec);
  mutated.components.schemas.CalibrationUpdate.properties.steps_per_m.exclusiveMinimum = 0;
  if (oas30ComplianceProblems(mutated).length === 0) {
    throw new Error('CalibrationUpdate 被合规门禁静默放过');
  }
});

console.log('— submitTask(move_distance) 请求');
check('distance_m=0.3, speed_mps=0.15 受理', () => {
  const r = submitBody({ action: 'move_distance', distance_m: 0.3, speed_mps: 0.15 });
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('省略 speed_mps 合法（本轮不注入默认值，由 #87 决定）', () => {
  const r = submitBody({ action: 'move_distance', distance_m: 0.3 });
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('后退（负位移）合法', () => {
  const r = submitBody({ action: 'move_distance', distance_m: -0.2 });
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('无单位的 distance 被拒', () => {
  const r = submitBody({ action: 'move_distance', distance: 0.3 });
  if (r.valid) throw new Error('unitless distance accepted');
});
check('缺 action 被拒', () => {
  const r = submitBody({ distance_m: 0.3 });
  if (r.valid) throw new Error('missing action accepted');
});
check('直接 robot_move 形态被拒（不是 action 枚举值）', () => {
  const r = submitBody({ action: 'robot_move', distance_m: 0.3 });
  if (r.valid) throw new Error('robot_move accepted');
});
check('量程与默认速度未冻结（留给 #87 Runtime Guard）', () => {
  const move = spec.components.schemas.MoveDistanceRequest;
  const d = move.properties.distance_m;
  for (const key of ['minimum', 'maximum', 'x-min-abs', 'default']) {
    if (key in d) throw new Error(`distance_m 声明了没有一手依据的 ${key}`);
  }
  const s = move.properties.speed_mps;
  for (const key of ['maximum', 'default', 'exclusiveMinimum', 'exclusiveMaximum']) {
    if (key in s) throw new Error(`speed_mps 声明了没有一手依据的 ${key}`);
  }
  if (s['x-positive'] !== true) {
    throw new Error('speed_mps 必须用 x-positive 声明速度大小 > 0');
  }
  if (s.minimum !== 0) {
    throw new Error('speed_mps 必须声明 minimum: 0（负数由实例校验拒绝）');
  }
  if (move['x-default-policy']?.speed_mps !== 'deferred_to_runtime_guard') {
    throw new Error('省略 speed_mps 时的缺省策略没有声明为交给 #87');
  }
});
check('schema 层不发明量程：distance_m=1.0 不被拒（包线由 #87 判）', () => {
  const r = submitBody({ action: 'move_distance', distance_m: 1.0 });
  if (!r.valid) throw new Error('schema invented an unproven distance bound');
});
check('distance_m=0 被 x-nonzero 拒', () => {
  if (moveExtensionProblems({ distance_m: 0 }).length === 0) throw new Error('zero distance accepted');
});
check('speed_mps=0 被 x-positive 拒（OAS 3.0 无法在 schema 里写严格下界）', () => {
  // minimum: 0 只拒绝负数；0 本身必须由 x-positive 的执行器拒绝。
  if (moveExtensionProblems({ speed_mps: 0 }).length === 0) throw new Error('zero speed accepted');
  if (moveExtensionProblems({ speed_mps: 0.15 }).length) throw new Error('positive speed rejected');
});
check('负 speed_mps 被拒（方向由 distance_m 符号决定）', () => {
  const r = submitBody({ action: 'move_distance', distance_m: 0.3, speed_mps: -0.15 });
  if (r.valid) throw new Error('negative speed accepted');
});

console.log('— TaskHandle 只是引用');
check('{task_id} 是合法响应', () => {
  const r = submitResponse({ task_id: 'task-1' });
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('响应塞 goal_achieved 被拒', () => {
  const r = submitResponse({ task_id: 'task-1', goal_achieved: true });
  if (r.valid) throw new Error('goal_achieved leaked into TaskHandle');
});
check('响应缺 task_id 被拒', () => {
  const r = submitResponse({ status: 'accepted' });
  if (r.valid) throw new Error('handle without task_id accepted');
});

console.log('— TaskResult：lifecycle / goal_achieved / evidence 分账');
check('现有查询投影（无 episode/result）仍然合法', () => {
  const base = {
    task_id: 't-0001',
    capability: 'task_submit',
    state: 'running',
    progress: 0.4,
    started_at: 1_700_000_000_000,
    cancelable: true,
    exclusivity: 'motion',
  };
  const r = taskResponse(base);
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('运行中的任务可暴露打开的 ActionEpisode', () => {
  const episode = {
    episode_id: 'ep-1',
    task_id: 't-1',
    action: 'move_distance',
    started_at: 1_700_000_000_000,
    finished_at: null,
    outcome: null,
  };
  const r = taskResponse(runningTask({ episode }));
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('终态任务可带已结束的 ActionEpisode', () => {
  const episode = {
    episode_id: 'ep-1',
    task_id: 't-1',
    action: 'move_distance',
    started_at: 1_700_000_000_000,
    finished_at: 1_700_000_001_000,
    outcome: 'completed',
  };
  const withEpisode = taskResponse({
    ...taskProjection({ lifecycle: 'completed', goal_achieved: null, evidence: 'board_reported' }),
    episode,
  });
  if (!withEpisode.valid) throw new Error(JSON.stringify(withEpisode.errors));
});
check('ActionEpisode.outcome 只能是终态枚举（不能写 running）', () => {
  const r = taskResponse(
    runningTask({
      episode: {
        episode_id: 'ep-1',
        task_id: 't-1',
        action: 'move_distance',
        started_at: 1_700_000_000_000,
        finished_at: null,
        outcome: 'running',
      },
    }),
  );
  if (r.valid) throw new Error('non-terminal outcome accepted in ActionEpisode');
});
check('ActionEpisode 夹带 goal_achieved 被拒', () => {
  const r = taskResponse(
    runningTask({
      episode: {
        episode_id: 'ep-1',
        task_id: 't-1',
        action: 'move_distance',
        started_at: 1_700_000_000_000,
        finished_at: null,
        outcome: null,
        goal_achieved: true,
      },
    }),
  );
  if (r.valid) throw new Error('goal_achieved leaked into ActionEpisode');
});
check('ActionEpisode 缺 task_id 被拒', () => {
  const r = taskResponse(
    runningTask({
      episode: { episode_id: 'ep-1', action: 'move_distance', started_at: 1_700_000_000_000 },
    }),
  );
  if (r.valid) throw new Error('episode without task_id accepted');
});
check('开环完成：completed + null + board_reported 合法', () => {
  const r = taskResponse(taskProjection({ lifecycle: 'completed', goal_achieved: null, evidence: 'board_reported' }));
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('传感器验证达成：completed + true + sensor_verified 合法', () => {
  const r = taskResponse(taskProjection({ lifecycle: 'completed', goal_achieved: true, evidence: 'sensor_verified' }));
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('失败：failed + null + unknown 合法', () => {
  const r = taskResponse(taskProjection({ lifecycle: 'failed', goal_achieved: null, evidence: 'unknown' }));
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('伪造物理完成：completed + true + board_reported 被拒', () => {
  const result = { lifecycle: 'completed', goal_achieved: true, evidence: 'board_reported' };
  const r = taskResponse(taskProjection(result));
  if (!r.valid && (r.errors ?? []).length) return; // schema 或策略任一拒绝都算
  if (resultPolicyProblems(result).length === 0) throw new Error('fabricated completion accepted');
});
check('failed 却写 goal_achieved=false 被策略拒', () => {
  const result = { lifecycle: 'failed', goal_achieved: false, evidence: 'sensor_verified' };
  if (resultPolicyProblems(result).length === 0) throw new Error('non-null goal on failed accepted');
});
check('有证据证明未达成：completed + false + sensor_verified 合法', () => {
  const result = { lifecycle: 'completed', goal_achieved: false, evidence: 'sensor_verified' };
  const r = taskResponse(taskProjection(result));
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
  const problems = resultPolicyProblems(result);
  if (problems.length) throw new Error(problems.join('; '));
});
check('completed + false + board_reported 被拒（false 必须是有证据的否定）', () => {
  const result = { lifecycle: 'completed', goal_achieved: false, evidence: 'board_reported' };
  if (resultPolicyProblems(result).length === 0) throw new Error('unsupported false verdict accepted');
});
check('completed + false + unknown 被拒（unknown 只能是 null）', () => {
  const result = { lifecycle: 'completed', goal_achieved: false, evidence: 'unknown' };
  if (resultPolicyProblems(result).length === 0) throw new Error('unknown evidence carried a verdict');
});
check('错误状态 paused 被拒（不是合法 lifecycle）', () => {
  const r = taskResponse(taskProjection({ lifecycle: 'paused', goal_achieved: null, evidence: 'unknown' }));
  if (r.valid) throw new Error('paused accepted as TaskResult.lifecycle');
});
check('goal_achieved 字符串被拒', () => {
  const r = taskResponse(taskProjection({ lifecycle: 'completed', goal_achieved: 'yes', evidence: 'unknown' }));
  if (r.valid) throw new Error('string goal_achieved accepted');
});
check('evidence 拼写错误被拒', () => {
  const r = taskResponse(taskProjection({ lifecycle: 'completed', goal_achieved: null, evidence: 'board-reported' }));
  if (r.valid) throw new Error('unknown evidence accepted');
});

console.log('— TaskFeedback：只是生命周期/进度投影');
check('合法 TaskFeedback（可带 episode_id）', () => {
  const problems = feedbackProblems({ task_id: 't-1', episode_id: 'ep-1', state: 'running', progress: 0.4 });
  if (problems.length) throw new Error(problems.join('; '));
});
check('TaskFeedback 夹带 goal_achieved 被拒', () => {
  const problems = feedbackProblems({ task_id: 't-1', state: 'completed', progress: 1, goal_achieved: true });
  if (problems.length === 0) throw new Error('goal_achieved accepted in TaskFeedback');
});
check('TaskFeedback 夹带 evidence 被拒', () => {
  const problems = feedbackProblems({ task_id: 't-1', state: 'completed', progress: 1, evidence: 'board_reported' });
  if (problems.length === 0) throw new Error('evidence accepted in TaskFeedback');
});
check('TaskFeedback.state 只接受 TaskState（interrupted 不是状态）', () => {
  const problems = feedbackProblems({ task_id: 't-1', state: 'interrupted', progress: 0 });
  if (problems.length === 0) throw new Error('TaskResult.lifecycle accepted as TaskFeedback.state');
});
check('TaskFeedback.progress 越界被拒', () => {
  const problems = feedbackProblems({ task_id: 't-1', state: 'running', progress: 1.5 });
  if (problems.length === 0) throw new Error('out-of-range progress accepted');
});

console.log('— motion.done / motion.aborted');
const doneSpec = eventOf('motion.done').payload;
const abortedSpec = eventOf('motion.aborted').payload;
const donePayload = { task_id: 't-1', episode_id: 'ep-1', action: 'move_distance', evidence: 'board_reported' };
check('合法 motion.done（只表达动作结束）', () => {
  const problems = payloadProblems(doneSpec, donePayload);
  if (problems.length) throw new Error(problems.join('; '));
});
check('motion.done 夹带 goal_achieved 被拒', () => {
  const problems = payloadProblems(doneSpec, { ...donePayload, goal_achieved: true });
  if (problems.length === 0) throw new Error('goal_achieved accepted in motion.done');
});
check('motion.done 冒充 sensor_verified 被拒', () => {
  const problems = payloadProblems(doneSpec, { ...donePayload, evidence: 'sensor_verified' });
  if (problems.length === 0) throw new Error('sensor_verified accepted in motion.done');
});
check('motion.done 缺 episode_id 被拒', () => {
  const { episode_id, ...rest } = donePayload;
  const problems = payloadProblems(doneSpec, rest);
  if (problems.length === 0) throw new Error('missing episode_id accepted');
});
check('motion.done 按策略最多得到 goal_achieved=null', () => {
  const policy = spec.components.schemas.TaskResult['x-task-result-policy'].motion_done_implies;
  if (policy.goal_achieved !== null) throw new Error('motion.done policy implies a goal verdict');
  if (JSON.stringify(policy.applies_when_state_in) !== JSON.stringify(['running'])) {
    throw new Error('motion.done may close a task that is not running');
  }
  const derived = { lifecycle: policy.lifecycle, goal_achieved: policy.goal_achieved, evidence: policy.evidence };
  if (resultPolicyProblems(derived).length) throw new Error('derived result violates policy');
  if (resultPolicyProblems({ ...derived, goal_achieved: true }).length === 0) {
    throw new Error('policy allows fabricating goal_achieved after motion.done');
  }
});

// 用契约里声明的策略模拟 #86 的事件归并。先算出「粗心实现会写入的候选结果」，
// 再应用 terminal arbitration / applies_when_state_in 守卫；守卫失效时下面的
// 深比较会抓到 state、result 或 episode 的任意字段被改写，而不是只看一个字段。
const MOTION_EVENTS = {
  'motion.done': {
    lateKey: 'late_motion_done',
    implied: () => spec.components.schemas.TaskResult['x-task-result-policy'].motion_done_implies,
    candidate: (task, implied) => ({
      ...task,
      state: 'completed',
      progress: 1,
      finished_at: 1_700_000_002_000,
      cancelable: false,
      result: { lifecycle: implied.lifecycle, goal_achieved: implied.goal_achieved, evidence: implied.evidence },
    }),
  },
  'motion.aborted': {
    lateKey: 'late_motion_aborted',
    implied: () => ({ applies_when_state_in: ['running'] }),
    candidate: (task) => ({
      ...task,
      state: 'cancelled',
      finished_at: 1_700_000_002_000,
      cancelable: false,
      episode: { ...task.episode, finished_at: 1_700_000_002_000, outcome: 'interrupted', reason: 'stop' },
      result: { lifecycle: 'interrupted', goal_achieved: null, evidence: 'unknown', reason: 'stop' },
    }),
  },
};

function mergeMotionEvent(task, type) {
  const policy = spec.components.schemas.TaskResult['x-task-result-policy'];
  const ev = MOTION_EVENTS[type];
  const implied = ev.implied();
  const candidate = ev.candidate(task, implied);
  const arbitration = policy.terminal_arbitration;
  if (arbitration.terminal_states.includes(task.state) && arbitration[ev.lateKey] === 'ignored') return task;
  if (!implied.applies_when_state_in.includes(task.state)) return task;
  return candidate;
}

const terminalTask = (state, result, outcome) => ({
  task_id: 't-1',
  capability: 'task_submit',
  state,
  progress: state === 'completed' ? 1 : 0.3,
  started_at: 1_700_000_000_000,
  finished_at: 1_700_000_001_000,
  cancelable: false,
  exclusivity: 'motion',
  episode: {
    episode_id: 'ep-1',
    task_id: 't-1',
    action: 'move_distance',
    started_at: 1_700_000_000_000,
    finished_at: 1_700_000_001_000,
    outcome,
  },
  result,
});

const TERMINAL_TASKS = {
  completed: terminalTask(
    'completed',
    { lifecycle: 'completed', goal_achieved: true, evidence: 'sensor_verified' },
    'completed',
  ),
  failed: terminalTask(
    'failed',
    {
      lifecycle: 'failed',
      goal_achieved: null,
      evidence: 'unknown',
      reason: 'board_abort',
      error: { code: 'E_BOARD', message: '板侧中止' },
    },
    'failed',
  ),
  cancelled: terminalTask(
    'cancelled',
    { lifecycle: 'cancelled', goal_achieved: null, evidence: 'unknown', reason: 'user_cancel' },
    'cancelled',
  ),
};

check('running 任务收到 motion.done → completed / null / board_reported', () => {
  const next = mergeMotionEvent(runningTask(), 'motion.done');
  if (next.state !== 'completed') throw new Error(`state ${next.state}`);
  if (next.result.goal_achieved !== null) throw new Error('motion.done produced a goal verdict');
  if (next.result.evidence !== 'board_reported') throw new Error('motion.done evidence is not board_reported');
});
check('终态 fixture 本身是合法 Task 投影', () => {
  for (const [state, task] of Object.entries(TERMINAL_TASKS)) {
    const r = taskResponse(task);
    if (!r.valid) throw new Error(`${state}: ${JSON.stringify(r.errors)}`);
  }
});
check('安全停止投影合法：state=cancelled 但 lifecycle/episode=interrupted', () => {
  const stopped = terminalTask(
    'cancelled',
    { lifecycle: 'interrupted', goal_achieved: null, evidence: 'unknown', reason: 'user_stop_api' },
    'interrupted',
  );
  const r = taskResponse(stopped);
  if (!r.valid) throw new Error(JSON.stringify(r.errors));
});
check('契约机器可读：cancelled 的 interrupted 例外与 task.* reason 映射', () => {
  const policy = spec.components.schemas.TaskResult['x-task-result-policy'];
  const lifecycle = policy?.cancelled_state_lifecycle;
  if (lifecycle?.default !== 'cancelled') throw new Error('缺少 cancelled 默认 lifecycle');
  const interrupted = lifecycle.interrupted_reasons ?? [];
  const plain = lifecycle.cancelled_reasons ?? [];
  if (interrupted.some((r) => plain.includes(r))) throw new Error('reason 同时映射到两种 lifecycle');
  for (const reason of ['stop', 'board_abort']) {
    if (!interrupted.includes(reason)) throw new Error(`${reason} 不是 interrupted`);
  }
  for (const reason of ['requested', 'pause_timeout', 'deadline']) {
    if (!plain.includes(reason)) throw new Error(`${reason} 被误升级为 interrupted`);
  }
  const mapping = policy.event_reason_mapping;
  for (const [state, type] of [['failed', 'task.failed'], ['cancelled', 'task.cancelled']]) {
    const allowed = eventOf(type).payload.reason.enum;
    const table = mapping[state];
    for (const [source, target] of Object.entries(table.map)) {
      if (!allowed.includes(target)) throw new Error(`${state}.${source} → ${target} 越出契约枚举`);
    }
    if (!allowed.includes(table.fallback)) throw new Error(`${state}.fallback 越出契约枚举`);
  }
});
check('TaskFeedback 缺 episode_id 被拒（GH-86 受理即建 ActionEpisode）', () => {
  const problems = feedbackProblems({ task_id: 't-1', state: 'completed', progress: 1 });
  if (problems.length === 0) throw new Error('missing episode_id accepted in TaskFeedback');
});
for (const type of Object.keys(MOTION_EVENTS)) {
  for (const [state, terminal] of Object.entries(TERMINAL_TASKS)) {
    check(`${state} 任务晚到 ${type} 不改写完整 task/result/episode`, () => {
      const ev = MOTION_EVENTS[type];
      // 先证明候选确实会改写终态，否则下面的深比较是空转。
      assert.notDeepStrictEqual(ev.candidate(terminal, ev.implied()), terminal);
      const next = mergeMotionEvent(structuredClone(terminal), type);
      assert.deepStrictEqual(next, terminal);
    });
  }
}
check('paused 任务不被 motion.done 改成 completed', () => {
  const next = mergeMotionEvent({ task_id: 't-1', state: 'paused' }, 'motion.done');
  if (next.state !== 'paused') throw new Error('motion.done closed a paused task');
});
check('契约声明 terminal arbitration wins（done 与 aborted 都忽略）', () => {
  const policy = spec.components.schemas.TaskResult['x-task-result-policy'].terminal_arbitration;
  if (policy.rule !== 'first_terminal_wins') throw new Error('terminal arbitration rule missing');
  if (JSON.stringify(policy.terminal_states) !== JSON.stringify(['completed', 'failed', 'cancelled'])) {
    throw new Error('terminal state set drifted');
  }
  for (const key of ['late_motion_done', 'late_motion_aborted']) {
    if (policy[key] !== 'ignored') throw new Error(`${key} is not ignored`);
  }
});
check('合法 motion.aborted', () => {
  const problems = payloadProblems(abortedSpec, {
    task_id: 't-1',
    episode_id: 'ep-1',
    action: 'move_distance',
    reason: 'stop',
    evidence: 'unknown',
  });
  if (problems.length) throw new Error(problems.join('; '));
});
check('motion.aborted 声明 sensor_verified 被拒', () => {
  const problems = payloadProblems(abortedSpec, {
    task_id: 't-1',
    episode_id: 'ep-1',
    action: 'move_distance',
    reason: 'stop',
    evidence: 'sensor_verified',
  });
  if (problems.length === 0) throw new Error('sensor_verified accepted in motion.aborted');
});
check('task.completed 夹带 goal_achieved 被拒', () => {
  const problems = payloadProblems(eventOf('task.completed').payload, {
    task_id: 't-1',
    capability: 'task_submit',
    goal_achieved: true,
  });
  if (problems.length === 0) throw new Error('goal_achieved accepted in task.completed');
});
check('task.completed 能投影为 TaskFeedback（episode_id/state/progress）', () => {
  const payload = {
    task_id: 't-1',
    episode_id: 'ep-1',
    capability: 'task_submit',
    state: 'completed',
    progress: 1,
  };
  const problems = payloadProblems(eventOf('task.completed').payload, payload);
  if (problems.length) throw new Error(problems.join('; '));
  const feedback = feedbackProblems({
    task_id: payload.task_id,
    episode_id: payload.episode_id,
    state: payload.state,
    progress: payload.progress,
  });
  if (feedback.length) throw new Error(feedback.join('; '));
});
check('task.cancelled 的安全停止 reason 只能是契约稳定码', () => {
  const cancelledSpec = eventOf('task.cancelled').payload;
  const legal = {
    task_id: 't-1',
    episode_id: 'ep-1',
    capability: 'task_submit',
    state: 'cancelled',
    progress: 0.3,
    reason: 'stop',
  };
  const problems = payloadProblems(cancelledSpec, legal);
  if (problems.length) throw new Error(problems.join('; '));
  const leaked = payloadProblems(cancelledSpec, { ...legal, reason: 'user_stop_api' });
  if (leaked.length === 0) throw new Error('internal cause leaked into task.cancelled.reason');
});
check('task.completed 缺 episode_id / state / progress 被拒', () => {
  for (const key of ['episode_id', 'state', 'progress']) {
    const payload = {
      task_id: 't-1',
      episode_id: 'ep-1',
      capability: 'task_submit',
      state: 'completed',
      progress: 1,
    };
    delete payload[key];
    if (payloadProblems(eventOf('task.completed').payload, payload).length === 0) {
      throw new Error(`missing ${key} accepted in task.completed`);
    }
  }
});

console.log('— 无 id 串口 stop 不产生板侧确认');
const stopPolicy = events.stop_confirmation;
check('写成功最多是 requested', () => {
  if (stopPolicy.write_success_is !== 'requested') throw new Error('write success is not requested');
});
check('无 id 的 stop 上限是 unknown', () => {
  if (stopPolicy.unaddressed_stop.request_has_id !== false) throw new Error('unaddressed stop claims an id');
  if (stopPolicy.unaddressed_stop.max_state !== 'unknown') throw new Error('unaddressed stop can reach confirmed');
});
check('确认必须有匹配 request id 的板侧应答', () => {
  if (stopPolicy.confirmed_requires !== 'board_stop_reply_with_matching_request_id') {
    throw new Error('confirmed does not require a matching board reply');
  }
});
check('allowed stop states 推导：无 id 永远不含 confirmed', () => {
  const unaddressed = stopPolicy.unaddressed_stop.allowed_states;
  if (unaddressed.includes('confirmed')) throw new Error('unaddressed stop allows confirmed');
  if (!stopPolicy.states.includes('confirmed')) throw new Error('addressed stop cannot be confirmed');
});

console.log('— 不新增 Codex 设备原语 / robot_move 工具');
check('mcp-tools.json 不含 task_submit / robot_move / move_distance', () => {
  const tools = JSON.parse(fs.readFileSync(path.join(ROOT, 'generated', 'mcp-tools.json'), 'utf8'));
  const bad = tools.map((t) => t.name).filter((n) => /task_submit|robot_move|move_distance/.test(n));
  if (bad.length) throw new Error(`unexpected tools: ${bad.join(', ')}`);
});
check('公开操作里没有 robot_move', () => {
  const ops = Object.values(spec.paths ?? {}).flatMap((item) =>
    ['get', 'post', 'put', 'delete', 'patch'].map((m) => item[m]?.operationId).filter(Boolean),
  );
  if (ops.includes('robot_move')) throw new Error('robot_move is declared');
});

if (failed) {
  console.log(`${failed} failed`);
  process.exit(1);
}
console.log('task/action contract checks passed');
