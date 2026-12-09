/**
 * 契约一致性测试（agentd 版）。
 *
 * 与 robotd 的 `tests/contract/test_contract_parity.py` 同一个思路：
 *   - `npm run contract:check` 保证「生成物 == 契约」；
 *   - 本文件保证「实现 == 契约」。
 * 两者缺一，契约就会漂移——最典型的形态是「代码里加了端点、契约没加」，
 * 或者「契约写了、代码没实现」，而 contract:check 对这两种都看不见。
 *
 * 读的是生成物（已由 check.mjs 证明与源一致），所以这里不需要解析 YAML。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const GEN = path.resolve(HERE, '..', '..', 'contracts', 'generated');

let failed = 0;
let checkCount = 0;
function check(name, cond, extra) {
  checkCount += 1;
  if (cond) console.log(`  ok   ${name}`);
  else {
    failed += 1;
    console.log(`  FAIL ${name}`, extra ?? '');
  }
}

function load(name) {
  const file = path.join(GEN, name);
  if (!fs.existsSync(file)) {
    throw new Error(`缺生成物 ${file}；先跑 npm run contract:all`);
  }
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

const endpoints = load('api-endpoints.json');

// ---------------------------------------------------------------- 1. 端点数与唯一性
console.log('— 端点清单');
const epKey = (e) => `${e.method} ${e.path}`;
const epKeys = endpoints.endpoints.map(epKey);
check('端点数量符合契约', epKeys.length === 20, `实际 ${epKeys.length}`);
check('端点无重复', new Set(epKeys).size === epKeys.length);
check('每个端点都有 operationId', endpoints.endpoints.every((e) => typeof e.operationId === 'string' && e.operationId));

// ---------------------------------------------------------------- 2. 实现 == 契约
// 这是本文件的核心：把「运行时真正注册的路由」和契约逐条比对。
console.log('— 实现注册的路由 == 契约声明的路由');
const { createRuntime, defaultConfig, makeLogger } = await import('../../src/agentd/service.ts');

const root = new URL('../../../work/agentd-test/contract-runtime', import.meta.url).pathname;
fs.rmSync(root, { recursive: true, force: true });
fs.mkdirSync(root, { recursive: true });

const runtime = await createRuntime(
  { ...defaultConfig(), httpPort: 0, dataDir: root, staticDir: null, logLevel: 'error', robotdUrl: 'http://127.0.0.1:1' },
  { log: makeLogger('error') },
);

try {
  // 契约里的端点分两类，必须分别核对：
  //   - 普通端点：必须真的注册进路由表；
  //   - WS 升级端点（契约标 x-websocket）：走 server.on('upgrade')，不在路由表里，
  //     所以核对它的路径是否被 upgrade handler 接受。两类都要查，不能因为「反正不在路由表」
  //     就把它从契约里删掉——那等于承认实现少了一部分接口。
  const regularEpKeys = endpoints.endpoints.filter((e) => !e.websocket).map(epKey);
  const wsEndpoints = endpoints.endpoints.filter((e) => e.websocket);

  const implRoutes = runtime.router.listRoutes().map((r) => `${r.method} ${r.template}`);

  const missingInImpl = regularEpKeys.filter((k) => !implRoutes.includes(k));
  const extraInImpl = implRoutes.filter((k) => !regularEpKeys.includes(k));

  check('契约里的普通端点都实现了', missingInImpl.length === 0, `缺：${missingInImpl.join(', ')}`);
  check('实现里没有契约外的普通端点', extraInImpl.length === 0, `多：${extraInImpl.join(', ')}`);

  // WS 端点走 server.on('upgrade')，不在路由表里。所以核对的是升级白名单 WS_PATHS，
  // 而不是把它从契约里删掉——删掉等于承认实现少了一部分接口。
  const { WS_PATHS } = await import('../../src/agentd/ws.ts');
  const wsContractPaths = wsEndpoints.map((e) => e.path).sort();
  const wsImplPaths = [...WS_PATHS].sort();
  check(
    'WS 白名单 == 契约里的 WS 端点',
    JSON.stringify(wsContractPaths) === JSON.stringify(wsImplPaths),
    `契约 ${wsContractPaths.join(',')} / 实现 ${wsImplPaths.join(',')}`,
  );

  // ------------------------------------------------------------ 3. 审批写入口禁令
  // ADR 与设计文档的硬约束：正常界面没有批准入口。
  // 契约里只要出现「批准」类写操作就算违规——不靠人工 review 保证。
  console.log('— 审批写入口禁令');
  const approvalWrites = endpoints.endpoints.filter(
    (e) => e.mutating && /approv/i.test(e.path) && !/^GET$/i.test(e.method),
  );
  check('契约里没有审批写入口', approvalWrites.length === 0, approvalWrites.map(epKey).join(', '));
  const approvalGet = endpoints.endpoints.filter((e) => /approv/i.test(e.path));
  check('审批只有只读端点', approvalGet.every((e) => e.method === 'GET'), approvalGet.map(epKey).join(', '));

  // ------------------------------------------------------------ 4. 只允许回环
  console.log('— 访问边界');
  const spec = load('openapi.json');
  const servers = spec.servers ?? [];
  check('servers 存在', servers.length > 0);
  check(
    'servers 全部是回环地址',
    servers.every((s) => /^https?:\/\/(127\.0\.0\.1|\[::1\]|localhost)(:\d+)?/.test(s.url)),
    servers.map((s) => s.url).join(', '),
  );

  // ------------------------------------------------------------ 5. 端点不得进 robotd 工具面
  console.log('— 两套生成物互不串门');
  const robotdTools = path.resolve(HERE, '..', '..', '..', 'contracts', 'generated', 'mcp-tools.json');
  if (fs.existsSync(robotdTools)) {
    const tools = JSON.parse(fs.readFileSync(robotdTools, 'utf8'));
    const toolNames = JSON.stringify(tools);
    const leaked = endpoints.endpoints.filter((e) => toolNames.includes(e.operationId));
    check('agentd 端点未出现在 robotd 工具面', leaked.length === 0, leaked.map((e) => e.operationId).join(', '));
  } else {
    check('robotd 生成物存在（用于串门检查）', false, `缺 ${robotdTools}`);
  }

  // ------------------------------------------------------------ 6. 事件登记表完整性
  console.log('— 事件登记表');
  const events = load('events.json');
  // templates 是数组（每条带 type 字段），不是以 type 为键的对象。
  const tpl = new Map(events.templates.map((t) => [t.type, t]));
  const types = events.templates.map((t) => t.type);
  // 与契约源逐个对齐，而不是硬编码总数：别的 PR 新增事件不应让本文件变红，
  // 漏登记（契约有、生成物没有）或多登记（生成物有、契约没有）必须变红。
  const aEventsSource = JSON.parse(
    fs.readFileSync(path.resolve(HERE, '..', '..', 'contracts', 'events.json'), 'utf8'),
  );
  const sourceTypes = aEventsSource.events.map((e) => e.type).sort();
  check(
    '登记的事件类型与契约源逐个对齐',
    JSON.stringify([...types].sort()) === JSON.stringify(sourceTypes),
    `契约 ${sourceTypes.length} / 生成物 ${types.length}`,
  );
  // R14 的语音事件必须登记：缺任何一条，robotd 的语音事件到了 agentd 会被
  // `isRegistered` 拒写（实测踩过——事件被静默丢掉，页面上什么都没有）。
  const speechRequired = [
    'speech.utterance_heard',
    'speech.no_speech',
    'speech.audio_unavailable',
    'speech.audio_recovered',
    'speech.spoken',
    'speech.speak_cancelled',
    'speech.speak_failed',
  ];
  const speechMissing = speechRequired.filter((t) => !tpl.has(t));
  check('R14 语音事件全部已登记', speechMissing.length === 0, speechMissing.join(', '));
  // GH-12 的会话回合事件必须登记：未登记就写不进去，上下文续接在时间线上会毫无痕迹。
  check('conversation.turn_joined 已登记', tpl.has('conversation.turn_joined'));
  check('conversation.turn_reset 已登记', tpl.has('conversation.turn_reset'));
  const joinedFields = tpl.get('conversation.turn_joined')?.payload_fields ?? [];
  check(
    'turn_joined 只带 turn_id/index（不含对话正文）',
    joinedFields.length === 2 && joinedFields.includes('turn_id') && joinedFields.includes('index'),
    joinedFields.join(','),
  );
  const resetFields = tpl.get('conversation.turn_reset')?.payload_fields ?? [];
  check(
    'turn_reset 只带 reason',
    resetFields.length === 1 && resetFields.includes('reason'),
    resetFields.join(','),
  );
  check('每条模板都有 title', events.templates.every((t) => t.title));
  check('每条模板都有 summary', events.templates.every((t) => t.summary));

  // GH-63：人物的观测事实面。没有这三条，robot_follow.target_track_id 就没有生产者，
  // 下游只能猜；但它们是事实（track 生命周期），不是身份判断。
  for (const type of ['person.appeared', 'person.moved', 'person.lost']) {
    check(`${type} 已登记`, tpl.has(type));
  }
  const identityEvents = types.filter((t) => /^person\.(identified|recognized|bound)$/.test(t));
  check('没有 person.identified / recognized / bound', identityEvents.length === 0, identityEvents.join(', '));

  // 恢复标志必须显式声明。`daemon.recovered` 名字里有 recovered，
  // 语义却是「上次没跑完」的告警——按名字猜会把它错标成「已恢复」。
  check('daemon.recovered 不是恢复事件', tpl.get('daemon.recovered')?.is_recovery === false);
  check('dependency.recovered 是恢复事件', tpl.get('dependency.recovered')?.is_recovery === true);
  check('store.recovered 是恢复事件', tpl.get('store.recovered')?.is_recovery === true);

  // 终结状态只有 `run.finished` 一条，五种结果靠 outcome 参数区分。
  // 注意 `run.cancelled` 是**取消这个动作**（用户点了取消），不是终态事件：
  // 终态仍然由随后的 run.finished(outcome=cancelled) 表达。两者不是一回事。
  const terminalByName = types.filter((t) => /^run\.(succeeded|failed|interrupted|outcome_unknown)$/.test(t));
  check('不存在按结果拆分的终态事件类型', terminalByName.length === 0, terminalByName.join(', '));
  check('run.finished 已登记', tpl.has('run.finished'));

  const finished = tpl.get('run.finished');
  // outcome_label 在 title 里（「任务{outcome_label}」），summary 是 {detail}。
  check('run.finished 用 outcome_label 表达结果', finished.title.includes('{outcome_label}'));
  check('run.finished 必填 outcome 字段', finished.required_fields.includes('outcome'));

  // GH-57：停止原因必须是结构化必填枚举，判据不得退化成中文 detail。
  const stopReq = tpl.get('safety.stop_requested');
  check('safety.stop_requested 已登记', Boolean(stopReq));
  check('safety.stop_requested 必填 cause', stopReq?.required_fields.includes('cause') === true);
  const stopSource = aEventsSource.events.find((e) => e.type === 'safety.stop_requested');
  const requiredCauses = [
    'user_voice',
    'user_stop_api',
    'obstacle',
    'watchdog_timeout',
    'param_out_of_range',
    'observation_stale',
    'device_lost',
    'bridge_exit',
    'internal_error',
  ];
  check(
    'cause 枚举覆盖九种停止来源',
    requiredCauses.every((c) => stopSource?.payload?.cause?.enum?.includes(c)),
    JSON.stringify(stopSource?.payload?.cause?.enum),
  );

  // GH-49：澄清事件必须带 question（与 run.waiting_input.question 同名），
  // 不能只留一个 reason 让用户猜「它到底问了什么」。
  const clarify = tpl.get('route.clarify');
  check('route.clarify 必填 question', clarify.required_fields.includes('question'));
  check('route.clarify summary 用 question', clarify.summary.includes('{question}'));
  check('route.clarify 的 reason 是可选的结构化原因', !clarify.required_fields.includes('reason'));

  // ------------------------------------------------------------ 7. 模板变量 == payload 字段（GH-67）
  // 事故：GH-63 把 route.clarify 的模板和 events.mjs 里它的 3 条断言一起退回，
  // 六条 CI lane 全绿——因为当时只对 16 个事件写了「名单式」断言，删断言也不会红。
  // 这里改成规则化门禁：对每一条已登记事件检查
  //   (a) 模板里的每个 {name} 必须来自 payload 字段或该事件显式声明的 derived_fields；
  //   (b) 引用的 payload 字段必须 required:true，或在该事件显式声明为可选例外。
  // 只锁结构（变量名/必填性），不锁文案：改措辞不会红，改变量来源会红。
  // 读契约源而不是只读生成物：改坏 events.json 本身也要立刻变红，不用等重新生成。
  console.log('— 事件模板变量（payload 字段 ∪ 显式派生变量）');
  const derivedCatalog = aEventsSource.template_context?.derived ?? {};
  const templateFields = ['title', 'summary', 'advice', 'impact'];
  const sourceProblems = [];
  const requiredProblems = [];
  const declarationProblems = [];
  let templatedSummaries = 0;
  let summaryVars = 0;
  for (const ev of aEventsSource.events ?? []) {
    const payload = ev.payload ?? {};
    const derived = Array.isArray(ev.derived_fields) ? ev.derived_fields : [];
    const optional = ev.optional_template_fields ?? {};
    const used = new Map();
    for (const field of templateFields) {
      const text = ev[field];
      if (typeof text !== 'string') continue;
      for (const m of text.matchAll(/\{([a-z0-9_]+)\}/g)) {
        if (!used.has(m[1])) used.set(m[1], new Set());
        used.get(m[1]).add(field);
      }
    }
    for (const [v, fields] of used) {
      const where = [...fields].join('/');
      if (!(v in payload) && !derived.includes(v)) {
        sourceProblems.push(`${ev.type}.${where} {${v}} 不在 payload，也不是该事件声明的 derived_fields`);
      }
      if (v in payload && payload[v]?.required !== true && !(v in optional)) {
        requiredProblems.push(
          `${ev.type}.${where} {${v}} 是可选字段（会渲染成空），需要 optional_template_fields 显式声明`,
        );
      }
    }
    for (const name of derived) {
      if (!(name in derivedCatalog)) {
        declarationProblems.push(`${ev.type}.derived_fields ${name} 未在 template_context.derived 登记`);
      }
      if (name in payload) declarationProblems.push(`${ev.type}.derived_fields ${name} 与 payload 字段同名`);
      if (!used.has(name)) declarationProblems.push(`${ev.type}.derived_fields ${name} 未被任何模板使用`);
    }
    for (const name of Object.keys(optional)) {
      if (!(name in payload)) declarationProblems.push(`${ev.type}.optional_template_fields ${name} 不是 payload 字段`);
      if (!used.has(name)) declarationProblems.push(`${ev.type}.optional_template_fields ${name} 未被任何模板使用`);
    }
    const summaryUsed = [...used.entries()]
      .filter(([, fields]) => fields.has('summary'))
      .map(([v]) => v)
      .sort();
    if (summaryUsed.length) {
      templatedSummaries += 1;
      summaryVars += summaryUsed.length;
      const origin = (v) => (v in payload ? `payload.${v}` : `derived.${v}`);
      console.log(`  · ${ev.type}: ${summaryUsed.map((v) => `{${v}} → ${origin(v)}`).join(', ')}`);
    }
  }
  console.log(`  共 ${templatedSummaries} 条 summary 含模板变量（${summaryVars} 个变量），逐条检查来源与必填性`);
  check(
    'summary/title/advice/impact 的模板变量都有来源（payload 字段或该事件的 derived_fields）',
    sourceProblems.length === 0,
    sourceProblems.join('；'),
  );
  check(
    '模板变量都是必填字段，或已在该事件显式声明为可选例外',
    requiredProblems.length === 0,
    requiredProblems.join('；'),
  );
  check(
    'derived_fields / optional_template_fields 声明与模板实际使用一致',
    declarationProblems.length === 0,
    declarationProblems.join('；'),
  );

  // GH-88：agentd 只接收 robotd 判定为复杂的 cognitive.request。
  const { NODE_EVENT_TYPES } = await import('../../src/agentd/robotd-events.ts');
  check('agentd 订阅 cognitive.request', NODE_EVENT_TYPES.includes('cognitive.request'));
  check('agentd 不订阅 speech.partial', !NODE_EVENT_TYPES.includes('speech.partial'));
  check('agentd 不订阅 audio.state', !NODE_EVENT_TYPES.includes('audio.state'));
  check('agentd 不订阅任何 pcm/audio 流事件', !NODE_EVENT_TYPES.some((t) => /pcm|realtime|localaudio/i.test(t)));
  const codexHarness = fs.readFileSync(
    path.resolve(HERE, '..', '..', 'src', 'agentd', 'harness-codex.ts'),
    'utf8',
  );
  check(
    'Codex 基线配置没有麦克风/PCM/realtime/localAudio',
    !/microphone|pcm|realtime|localAudio/i.test(codexHarness),
  );
} finally {
  await runtime.close();
}

// ---------------------------------------------------------------- 8. 断言数量下限（GH-67）
// 本文件在本条改动之前（main 8720355）实际执行 41 条 check；
// 本条新增 3 条通用模板门禁，所以下限取 45（含本行自身）。
// 下限取「改动完成后的当前总数」而不是改动前的 41：若取 41，删掉新增的 3 条里任意一条
// 总数仍是 41~44，门禁照绿——那正是 GH-63「契约和测试一起退」的形态。
// check() 的参数先求值、再在函数体内自增计数，所以这里 +1 表示「含本行自身」。
check('events.mjs 的 check 数量不少于基线', checkCount + 1 >= 45, `实际 ${checkCount + 1}`);

console.log('');
if (failed > 0) {
  console.log(`${failed} 项失败`);
  process.exit(1);
}
console.log('全部通过');
