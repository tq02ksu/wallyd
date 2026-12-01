/**
 * `@openai/codex-sdk` 适配层（GH-10）。
 *
 * 这是**唯一** import 模型 SDK 的文件。执行器（harness.ts）只认结构化接口，
 * 因此单测不需要 361 MB 的原生二进制，也不需要网络。
 *
 * 隔离要点：
 * - `codexPathOverride` 指向 `--harness` 给的二进制，不用 PATH 里的主机 codex；
 * - 显式 `env`（buildCodexEnv）让 SDK 不继承 `process.env`；
 * - `CODEX_HOME` 永远是 codexHomePath()，主机 `~/.codex` 不可达；
 * - 模型看不到 robotd 的 HTTP 直连：不开网络、不注册任何 MCP server。
 */
import type {
  HarnessClientOptions,
  HarnessClientFactory,
  HarnessClientLike,
  HarnessEvent,
  HarnessStream,
  HarnessThreadLike,
} from './harness.ts';
import { buildCodexEnv } from './harness.ts';

/** Codex thread 的基线参数。没有任何音频/采样/实时通道字段（GH-88 判据）。 */
export interface CodexThreadOptions {
  sandboxMode: 'read-only';
  approvalPolicy: 'never';
  workingDirectory: string;
  skipGitRepoCheck: true;
  networkAccessEnabled: false;
  webSearchMode: 'disabled';
  model?: string;
}

/**
 * 唯一的 thread 参数构造点，导出以便测试直接断言基线参数（不 spawn 模型进程）。
 * 机器人任务只给结构化文本：这里不接收也不传递任何音频通道、采样数据或麦克风句柄。
 */
export function buildCodexThreadOptions(
  opts: Pick<HarnessClientOptions, 'workingDirectory' | 'model'>,
): CodexThreadOptions {
  return {
    // 读只读、无网络：模型只能做理解与规划，副作用必须走受管工具面。
    sandboxMode: 'read-only',
    approvalPolicy: 'never',
    workingDirectory: opts.workingDirectory,
    skipGitRepoCheck: true,
    networkAccessEnabled: false,
    webSearchMode: 'disabled',
    ...(opts.model ? { model: opts.model } : {}),
  };
}

export const createCodexHarnessClient: HarnessClientFactory = async (opts) => {
  const { Codex } = await import('@openai/codex-sdk');

  const codex = new Codex({
    codexPathOverride: opts.binary,
    apiKey: opts.apiKey,
    // 显式传入后 SDK 不再继承 process.env。
    env: buildCodexEnv(process.env, opts.codexHome, opts.apiKey),
    config: {
      // 机器人任务不需要联网检索；关掉它也减少数据出本机的路径。
      web_search: 'disabled',
    },
  });

  const threadOptions = buildCodexThreadOptions(opts);

  return {
    startThread: () => adaptThread(codex.startThread(threadOptions)),
    resumeThread: (threadId: string) => adaptThread(codex.resumeThread(threadId, threadOptions)),
  } satisfies HarnessClientLike;
};

function adaptThread(thread: {
  id: string | null;
  runStreamed(input: string, opts?: { signal?: AbortSignal }): Promise<{ events: AsyncIterable<unknown> }>;
}): HarnessThreadLike {
  return {
    get id() {
      return thread.id;
    },
    async runStreamed(input, opts): Promise<HarnessStream> {
      const streamed = await thread.runStreamed(input, opts);
      return { events: toHarnessEvents(streamed.events) };
    },
  };
}

async function* toHarnessEvents(events: AsyncIterable<unknown>): AsyncIterable<HarnessEvent> {
  for await (const event of events) yield event as HarnessEvent;
}
