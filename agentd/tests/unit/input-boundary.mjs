/**
 * GH-88：agentd/Codex 基线不持有麦克风、PCM 或实时音频通道。
 *
 * robotd 把复杂文本以 `cognitive.request {text, context}` 交给 agentd；
 * `speech.final` 只是审计事实，`speech.partial` / `audio.state` 不订阅。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { NODE_EVENT_TYPES } from '../../src/agentd/robotd-events.ts';
import { Store } from '../../src/agentd/store.ts';
import { EventLog, loadRegistry } from '../../src/agentd/events.ts';
import { RunService } from '../../src/agentd/runs.ts';
import { RobotdEventBridge } from '../../src/agentd/robotd-event-bridge.ts';
import { HarnessExecutor } from '../../src/agentd/harness.ts';
import { buildCodexThreadOptions } from '../../src/agentd/harness-codex.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '..', '..', 'src', 'agentd');

let failed = 0;
function check(name, cond, extra) {
  if (cond) console.log(`  ok   ${name}`);
  else {
    failed += 1;
    console.log(`  FAIL ${name}`, extra ?? '');
  }
}

check('订阅 cognitive.request', NODE_EVENT_TYPES.includes('cognitive.request'));
check('不订阅 speech.partial', !NODE_EVENT_TYPES.includes('speech.partial'));
check('不订阅 audio.state', !NODE_EVENT_TYPES.includes('audio.state'));
check(
  '订阅表没有 PCM/realtime/localAudio 流',
  !NODE_EVENT_TYPES.some((type) => /pcm|realtime|localaudio/i.test(type)),
  NODE_EVENT_TYPES.join(','),
);

const codexHarness = fs.readFileSync(path.join(SRC, 'harness-codex.ts'), 'utf8');
check(
  'Codex 适配层没有麦克风/PCM/realtime/localAudio 参数',
  !/microphone|pcm|realtime|localAudio/i.test(codexHarness),
);

// 扫描源码只能证明没有字面字段名；这里直接调用生产用的参数构造函数，把真实要交给
// Codex SDK 的 thread 参数记录下来（不 spawn 模型进程），断言它只有基线字段。
{
  const threadOptions = buildCodexThreadOptions({ workingDirectory: '/tmp/wally-boundary-ws' });
  const threadJson = JSON.stringify(threadOptions);
  const allowed = new Set([
    'sandboxMode',
    'approvalPolicy',
    'workingDirectory',
    'skipGitRepoCheck',
    'networkAccessEnabled',
    'webSearchMode',
    'model',
  ]);
  check(
    'Codex thread 参数只有基线字段',
    Object.keys(threadOptions).every((k) => allowed.has(k)),
    threadJson,
  );
  check(
    'Codex thread 参数没有音频通道/采样/麦克风句柄',
    !/pcm|realtime|localaudio|microphone|audio_|samples|sounddevice|avfoundation/i.test(threadJson),
    threadJson,
  );
  check(
    'Codex 基线保持只读、无网络、关闭检索',
    threadOptions.sandboxMode === 'read-only'
      && threadOptions.approvalPolicy === 'never'
      && threadOptions.networkAccessEnabled === false
      && threadOptions.webSearchMode === 'disabled',
    threadJson,
  );
}

const files = fs.readdirSync(SRC).filter((name) => name.endsWith('.ts'));
const audioCapture = [];
for (const name of files) {
  const text = fs.readFileSync(path.join(SRC, name), 'utf8');
  if (/getUserMedia|AudioContext|MediaRecorder|navigator\.mediaDevices/i.test(text)) {
    audioCapture.push(name);
  }
}
check('agentd 生产代码不打开浏览器/本地音频采集', audioCapture.length === 0, audioCapture.join(','));

const bridge = fs.readFileSync(path.join(SRC, 'robotd-event-bridge.ts'), 'utf8');
check('事件桥接收 cognitive.request', bridge.includes("case 'cognitive.request'"));

// ---------------------------------------------------------------- 真实调用记录
// 静态扫描只能证明源码里没有音频字段；这条用真实的 RobotdEventBridge → RunService
// → HarnessExecutor 跑一次复杂请求，并把实际传给 run / Codex 的输入记录下来。
{
  const root = path.resolve(HERE, '..', '..', '..', 'work', 'agentd-input-boundary-test');
  fs.rmSync(root, { recursive: true, force: true });
  fs.mkdirSync(root, { recursive: true });

  const store = new Store(path.join(root, 'agentd.sqlite'), { log: () => {} });
  const events = new EventLog(store, loadRegistry(), 'boot-input-boundary');
  const bridgeCalls = [];
  const codexCalls = [];
  const svc = new RunService({
    store,
    events,
    log: () => {},
    submitUtterance: (input) => {
      bridgeCalls.push(input);
      return svc.submitRun({
        prompt: input.text,
        source: 'asr',
        route: 'harness',
        idempotency_key: `asr:${input.utterance_id}`,
      });
    },
  });
  const robotdBridge = new RobotdEventBridge({
    events,
    store,
    hooks: { onUtteranceHeard: (input) => svc.dispatchUtterance(input) },
  });

  robotdBridge.handle({ type: 'speech.started', payload: { utterance_id: 'u-audio-free', aec_erle_db: 30 } });
  // partial 不应进入 agentd 的 run 路径（它不订阅 speech.partial）。
  robotdBridge.handle({ type: 'speech.partial', payload: { utterance_id: 'u-audio-free', revision: 1, text: '把桌上' } });
  robotdBridge.handle({
    type: 'speech.final',
    payload: { utterance_id: 'u-audio-free', text: '把桌上的杯子拿过来', stop_reason: 'endpoint' },
  });
  robotdBridge.handle({
    type: 'cognitive.request',
    payload: {
      request_id: 'cog-u-audio-free',
      utterance_id: 'u-audio-free',
      text: '把桌上的杯子拿过来',
      context: { source: 'voice', stop_reason: 'endpoint' },
    },
  });

  const callJson = JSON.stringify(bridgeCalls);
  const allowedKeys = new Set(['text', 'utterance_id', 'turn_id', 'speaker_id', 'stop_reason', 'started_at', 'echo']);
  check('真实桥 → 分发器只发生一次调用', bridgeCalls.length === 1, callJson);
  check(
    '调用参数只有文本/标识字段',
    bridgeCalls[0] ? Object.keys(bridgeCalls[0]).every((k) => allowedKeys.has(k)) : false,
    callJson,
  );
  check(
    '调用记录中没有 PCM/实时音频/麦克风句柄',
    !/pcm|realtime|localaudio|microphone|audio_buffer|audio_frame|samples/i.test(callJson),
    callJson,
  );

  const runRow = store.one(
    "SELECT * FROM runs WHERE idempotency_key = 'asr:u-audio-free' ORDER BY rowid DESC LIMIT 1",
  );
  check('复杂请求真的建了 run', Boolean(runRow), JSON.stringify(runRow?.status));

  const fakeClient = {
    startThread() {
      return {
        get id() {
          return null;
        },
        async runStreamed(input) {
          codexCalls.push(input);
          return {
            events: (async function* () {
              yield { type: 'thread.started', thread_id: 'thread-audio-free' };
              yield { type: 'item.completed', item: { id: 'm1', type: 'agent_message', text: '好的' } };
              yield { type: 'turn.completed', usage: {} };
            })(),
          };
        },
      };
    },
    resumeThread() {
      throw new Error('no resume expected');
    },
  };
  const executor = new HarnessExecutor({
    runs: svc,
    store,
    events,
    log: () => {},
    config: {
      binary: '/bin/true',
      codexHome: path.join(root, 'codex-home'),
      workingDirectory: path.join(root, 'workspace'),
      timeoutMs: 5000,
    },
    clientFactory: async () => fakeClient,
    sink: { write() {} },
    credentials: () => ({ apiKey: 'test-api-key' }),
  });
  const outcome = runRow ? await executor.run(runRow.run_id) : 'skipped';
  const codexJson = JSON.stringify(codexCalls);
  check('Harness 真的调用了一次模型', codexCalls.length === 1, codexJson);
  check('模型输入是纯文本', typeof codexCalls[0] === 'string', typeof codexCalls[0]);
  check('模型输入没有 PCM/实时音频/麦克风句柄', !/pcm|realtime|localaudio|microphone|audio_buffer|audio_frame|samples/i.test(codexJson), codexJson);
  check('Harness run 正常收尾', outcome === 'succeeded', String(outcome));

  store.close();
  fs.rmSync(root, { recursive: true, force: true });
}

console.log('');
if (failed > 0) {
  console.log(`${failed} 项失败`);
  process.exit(1);
}
console.log('全部通过');
