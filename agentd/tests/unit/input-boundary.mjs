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

console.log('');
if (failed > 0) {
  console.log(`${failed} 项失败`);
  process.exit(1);
}
console.log('全部通过');
