/**
 * robotd 事件 → agentd 语义事件（R14 / A11 的前置）。
 *
 * ## 边界
 *
 * robotd 只给**结构化**事件；`speech.final` 是音频事实，`cognitive.request` 是本地路由
 * 判定为复杂后才产生的请求。两者都不带「用户想干什么」以外的执行计划。
 * 这里只做**记录与关联**，不做意图解析——意图解析属于路由（A11），不在本模块。
 * 这是 R14 那条纪律的落点：「语音事件只供 agentd 路由，robotd 不解析通用自然语言命令」。
 *
 * ## 哪些进事件库、哪些不进
 *
 * | robotd 事件 | 处理 |
 * | --- | --- |
 * | `speech.final`（有文本） | → `speech.utterance_heard`（截断摘要，不存全文） |
 * | `speech.final`（空 / no_speech） | → `speech.no_speech`（如实记录「没听到」） |
 * | `cognitive.request` | → `onUtteranceHeard`（进入 agentd run 路径；simple/stop 已在 robotd） |
 * | `speech.tts_finished` | → `speech.spoken`（句数与实播句数） |
 * | `speech.tts_cancelled` | → `speech.speak_cancelled` |
 * | `device.lost`(audio) / `bridge_exit` | → `speech.audio_unavailable` |
 * | `device.ready`(audio) | → `speech.audio_recovered` |
 * | `speech.partial` / `audio.state` | **不入库**（高频，会淹没时间线） |
 * | `person.appeared` | → `person.appeared`（事实；同时登记活 track） |
 * | `person.moved` | → `person.moved`（事实；降频由 `EventLog` 按契约执行） |
 * | `person.lost` | → `person.lost`（事实；并立即删除指向该 track 的绑定） |
 *
 * ## 隐私
 *
 * 事件登记表的 `forbidden_payload_keys` 禁止 `raw_transcript`。这里**不写全文**，
 * 只写截断到 `EXCERPT_MAX` 字的摘要——事件库会被导出、被历史页展示、被审计阅读。
 */

import type { EventLog } from './events.ts';
import type { Store } from './store.ts';
import type { RobotdEvent } from './robotd-events.ts';
import type { FollowTargetRegistry } from './person-bindings.ts';

/** 摘要上限。超过就截断并标注，绝不把整段对话写进事件库。 */
export const EXCERPT_MAX = 80;

/**
 * 回声判定门限（dB）：`aec_erle_db` 是「参考电平 − 麦克风电平」的回声抑制量。
 * 小于该值说明麦克风几乎还是喇叭的声音。
 *
 * 这里判的是**「这句话是不是回声」**（审批 settle 的证据：echo=true 的 utterance 不能确认
 * 审批），不是「要不要停播」——后者由 robotd 的 `AudioRuntime` 用 `speech.gate` 单点判定。
 * 两处共用 `aec_erle_db` 与 6 dB 属已知重复门限，收敛需一并改 V08 的 settle 用例，另开 issue。
 */
export const ECHO_ERLE_MAX_DB = 6;

interface UtteranceStart {
  started_at: string;
  aec_erle_db: number | null;
  during_tts: boolean;
}

interface UtteranceContext {
  started_at?: string;
  echo: boolean;
  speaker_id?: string;
}

export interface SpeechRouterHooks {
  /** 收到一句定稿文本时调用（供 A11 路由使用）。默认没有消费者。 */
  onUtteranceHeard?: (input: {
    utterance_id: string;
    text: string;
    stop_reason?: string;
    route_hint?: string;
    /** 该轮 `speech.started` 的 robotd 时间戳（窗口因果判断用）。 */
    started_at?: string;
    /** 该轮是否是机器人自己 TTS 的回声（事实 + 门限判定，见 ECHO_ERLE_MAX_DB）。 */
    echo: boolean;
    /** 可选：上游说话人分段。未实现时省略，不做编号或推断。 */
    speaker_id?: string;
  }) => void;
  /**
   * 系统播报（审批复述）的真实终态。
   *
   * `ok:false` 包括被 stop 打断、桥退出、播报失败——调用方**不得**据此开启确认窗口。
   */
  onAnnouncementFinished?: (input: {
    approval_id: string;
    kind?: string;
    ok: boolean;
    reason?: string;
    response_id?: string;
    task_id?: string;
    played?: number;
  }) => void;
  /**
   * 任一播报（不限于审批复述）的真实终态。
   *
   * 结论播报用它把 `tts_finished` / `tts_cancelled` 关联回 run：
   * `ok:false` 只表示**话没说完**（如 barge-in），不能据此改 run 状态。
   */
  onSpeechOutcome?: (input: {
    response_id: string;
    task_id?: string;
    ok: boolean;
    reason?: string;
    chunks?: number;
    played?: number;
  }) => void;
  log?: (msg: string, extra?: Record<string, unknown>) => void;
}

/** 安全停止需要的最小 run 能力（结构类型，单测可直接传 RunService）。 */
export interface SafetyRunIndex {
  findRunByRobotTask(robotTaskId: string): { run_id: string; status: string } | null;
  cancelRun(runId: string, reason: string | null): unknown;
}

/** 契约 `safety.stop_requested.cause` 的枚举；不在表里的一律拒绝落库。 */
export const STOP_CAUSES = [
  'user_voice',
  'user_stop_api',
  'obstacle',
  'watchdog_timeout',
  'param_out_of_range',
  'observation_stale',
  'device_lost',
  'bridge_exit',
  'internal_error',
] as const;

export type StopCause = (typeof STOP_CAUSES)[number];

const TERMINAL_RUN_STATUSES = new Set([
  'succeeded',
  'failed',
  'cancelled',
  'interrupted',
  'outcome_unknown',
]);

export class RobotdEventBridge {
  private events: EventLog;
  private store: Store;
  private hooks: SpeechRouterHooks;
  private runs: SafetyRunIndex | null;
  private targets: FollowTargetRegistry | null;
  /** 上一次播报的摘要文本（按 response_id 存，用于 tts_finished 时带上 excerpt） */
  private speakText = new Map<string, string>();
  /** 待播报文本（按 task_id 存，等 tts_started 到达后转成 response_id 关联） */
  private pendingSpeak = new Map<string, string>();
  /** task_id → run_id：让播报事件能挂到发起它的 run 上（结论播报 GH-13）。 */
  private taskRun = new Map<string, string>();
  /** 上一次音频可用性，避免重复写同一状态 */
  private audioAvailable: boolean | null = null;
  /** 每一轮 `speech.started` 的事实，供确认窗口判断「窗口开启之后才开始」。 */
  private utteranceStarts = new Map<string, UtteranceStart>();
  /** final 已确认的一句话；等 robotd 的 cognitive.request 到达时再进入 run 路径。 */
  private utteranceContexts = new Map<string, UtteranceContext>();
  /** 正在播放的 TTS response；用于判断一轮 utterance 是否发生在播报期间。 */
  private activeResponses = new Set<string>();

  constructor(deps: {
    events: EventLog;
    store: Store;
    hooks?: SpeechRouterHooks;
    runs?: SafetyRunIndex;
    /**
     * 活 track 与绑定的唯一写入点（GH-68）。省略时不维护绑定（单测可只测事件转发）。
     * 桥只转发事实并同步生命周期，不做绑定判断。
     */
    targets?: FollowTargetRegistry;
  }) {
    this.events = deps.events;
    this.store = deps.store;
    this.hooks = deps.hooks ?? {};
    this.runs = deps.runs ?? null;
    this.targets = deps.targets ?? null;
  }

  /** 处理一条 robotd 事件。未知类型静默忽略（robotd 的事件面比 agentd 大）。 */
  handle(ev: RobotdEvent): void {
    try {
      this.route(ev);
    } catch (e: any) {
      this.hooks.log?.('翻译 robotd 事件失败', { type: ev.type, error: e.message });
    }
  }

  private route(ev: RobotdEvent): void {
    const p = (ev.payload ?? {}) as Record<string, unknown>;
    switch (ev.type) {
      case 'speech.final':
        this.onFinal(p);
        return;

      case 'cognitive.request':
        this.onCognitiveRequest(p);
        return;

      case 'speech.ignored': {
        // robotd 丢弃了一轮（例如另一轮还在进行）：这不只是 robotd 的日志，
        // 也要进 agentd 的同一条时间线。复用分发器已有的 observation 类型，
        // 不新增第二个「被忽略」语义。
        const utteranceId = typeof p.utterance_id === 'string' ? p.utterance_id : '';
        const reason = normIgnoredReason(p.reason);
        if (!utteranceId || !reason) {
          this.hooks.log?.('忽略无法识别的 speech.ignored', {
            utterance_id: utteranceId,
            reason: p.reason,
          });
          return;
        }
        this.hooks.log?.('robotd 丢弃了一轮语音', {
          utterance_id: utteranceId,
          reason,
        });
        this.emit(
          'observation.speech_ignored',
          { reason, utterance_id: utteranceId },
          typeof p.run_id === 'string' && p.run_id ? p.run_id : undefined,
        );
        return;
      }

      case 'speech.started':
        this.onStarted(ev.timestamp, p);
        return;

      case 'speech.tts_started':
        // 记下这次的文本，供 tts_finished 写摘要
        if (typeof p.task_id === 'string' && typeof p.response_id === 'string') {
          const txt = this.pendingSpeak.get(p.task_id);
          if (txt) this.speakText.set(p.response_id, txt);
        }
        if (typeof p.response_id === 'string' && p.response_id) this.activeResponses.add(p.response_id);
        return;

      case 'speech.tts_finished': {
        const finishedTask = typeof p.task_id === 'string' ? p.task_id : undefined;
        this.emit('speech.spoken', {
          response_id: String(p.response_id ?? ''),
          chunks: int(p.chunks),
          played: int(p.played),
          excerpt: this.speakText.get(String(p.response_id ?? '')),
          // 审批复述的「现在轮到你说」边界必须可观测：只靠 80 字 excerpt 会在长参数时被截掉。
          approval_id: typeof p.approval_id === 'string' && p.approval_id ? p.approval_id : undefined,
          kind: typeof p.kind === 'string' && p.kind ? p.kind : undefined,
        }, finishedTask ? this.taskRun.get(finishedTask) : undefined);
        this.hooks.onSpeechOutcome?.({
          response_id: String(p.response_id ?? ''),
          task_id: finishedTask,
          ok: true,
          chunks: int(p.chunks),
          played: int(p.played),
        });
        if (finishedTask) this.taskRun.delete(finishedTask);
        this.speakText.delete(String(p.response_id ?? ''));
        if (typeof p.response_id === 'string') this.activeResponses.delete(p.response_id);
        if (typeof p.approval_id === 'string' && p.approval_id) {
          this.hooks.onAnnouncementFinished?.({
            approval_id: p.approval_id,
            kind: typeof p.kind === 'string' ? p.kind : undefined,
            ok: true,
            response_id: typeof p.response_id === 'string' ? p.response_id : undefined,
            task_id: typeof p.task_id === 'string' ? p.task_id : undefined,
            played: playedValue(p.played),
          });
        }
        return;
      }

      case 'speech.tts_cancelled': {
        const cancelledTask = typeof p.task_id === 'string' ? p.task_id : undefined;
        this.emit('speech.speak_cancelled', {
          response_id: String(p.response_id ?? ''),
          reason: normCancelReason(p.reason),
          played: int(p.played),
        }, cancelledTask ? this.taskRun.get(cancelledTask) : undefined);
        this.hooks.onSpeechOutcome?.({
          response_id: String(p.response_id ?? ''),
          task_id: cancelledTask,
          ok: false,
          reason: normCancelReason(p.reason),
          played: int(p.played),
        });
        if (cancelledTask) this.taskRun.delete(cancelledTask);
        this.speakText.delete(String(p.response_id ?? ''));
        if (typeof p.response_id === 'string') this.activeResponses.delete(p.response_id);
        if (typeof p.approval_id === 'string' && p.approval_id) {
          this.hooks.onAnnouncementFinished?.({
            approval_id: p.approval_id,
            kind: typeof p.kind === 'string' ? p.kind : undefined,
            ok: false,
            reason: typeof p.reason === 'string' ? p.reason : 'interrupted',
            response_id: typeof p.response_id === 'string' ? p.response_id : undefined,
            task_id: typeof p.task_id === 'string' ? p.task_id : undefined,
            played: playedValue(p.played),
          });
        }
        return;
      }

      case 'speech.announce_failed':
        if (typeof p.approval_id === 'string' && p.approval_id) {
          this.hooks.onAnnouncementFinished?.({
            approval_id: p.approval_id,
            kind: typeof p.kind === 'string' ? p.kind : undefined,
            ok: false,
            reason: typeof p.reason === 'string' ? p.reason : 'announce_failed',
            task_id: typeof p.task_id === 'string' ? p.task_id : undefined,
          });
        }
        return;

      // ------------------------------------------------ 人物观测（GH-68）
      // 桥只转发**事实**：track 出现/移动/消失。是否把某条 track 绑到某个说话人、
      // 置信度够不够、要不要澄清，全部属于绑定层与路由层，不在桥里判断。
      case 'person.appeared':
        this.onPersonAppeared(p);
        return;

      case 'person.moved':
        this.onPersonMoved(p);
        return;

      case 'person.lost':
        this.onPersonLost(p);
        return;

      case 'device.lost':
        if (String(p.device) === 'audio') {
          this.setAudioAvailable(false, String(p.reason ?? '语音桥断开'));
        }
        return;

      case 'device.ready':
        if (String(p.device) === 'audio') {
          this.setAudioAvailable(true, String(p.format ?? 'ready'));
        }
        return;

      case 'safety.stop_requested':
        this.onSafetyStop(p);
        return;

      default:
        // speech.partial / audio.state / task.* / safety.stopped 等：不在这里落库。
        // task.* 有自己的语义事件产生点（runs）；safety.stopped 由 stop_requested 承载原因。
        return;
    }
  }

  /**
   * 安全停止（板侧看门狗/障碍物/掉线或用户停止）→ run 的结构化 blocking_reason。
   *
   * 归属只用 robotd 给出的 `task_id`；找不到对应 run 时只记事件，不猜
   * `activeRun()`，避免把无关的活动任务当成停止对象。
   * run 已终结时不改写状态（例如任务已经 succeeded，事后到的停止不能回溯改判）。
   */
  private onSafetyStop(p: Record<string, unknown>): void {
    const cause = typeof p.cause === 'string' && (STOP_CAUSES as readonly string[]).includes(p.cause)
      ? (p.cause as StopCause)
      : null;
    if (!cause) {
      this.hooks.log?.('忽略无合法 cause 的 safety.stop_requested', { cause: p.cause });
      return;
    }
    const state =
      p.state === 'requested' || p.state === 'confirmed' || p.state === 'unknown'
        ? p.state
        : 'unknown';
    const detail = typeof p.detail === 'string' && p.detail ? p.detail : cause;
    const taskId = typeof p.task_id === 'string' && p.task_id ? p.task_id : undefined;

    let runId: string | null = null;
    if (taskId && this.runs) {
      const run = this.runs.findRunByRobotTask(taskId);
      if (run) {
        runId = run.run_id;
        if (!TERMINAL_RUN_STATUSES.has(run.status)) {
          try {
            this.runs.cancelRun(run.run_id, cause);
          } catch (e: any) {
            this.hooks.log?.('安全停止写 run 终态失败', {
              run_id: run.run_id,
              cause,
              error: e?.message,
            });
          }
        }
      }
    }

    this.emit(
      'safety.stop_requested',
      { cause, state, detail, ...(runId ? { run_id: runId } : {}) },
      runId,
    );
  }

  // ---------------------------------------------------------------- 听
  private onStarted(timestamp: string, p: Record<string, unknown>): void {
    const utteranceId = String(p.utterance_id ?? '');
    if (!utteranceId) return;
    const erle = typeof p.aec_erle_db === 'number' && Number.isFinite(p.aec_erle_db)
      ? p.aec_erle_db
      : null;
    this.utteranceStarts.set(utteranceId, {
      started_at: timestamp,
      aec_erle_db: erle,
      // 播报期间开始的这一轮，最可能是机器人自己的声音（barge-in 当前关闭）。
      during_tts: this.activeResponses.size > 0,
    });
    if (this.utteranceStarts.size > 200) {
      const first = this.utteranceStarts.keys().next().value;
      if (first !== undefined) this.utteranceStarts.delete(first);
    }
  }

  private onFinal(p: Record<string, unknown>): void {
    const utteranceId = String(p.utterance_id ?? '');
    const text = typeof p.text === 'string' ? p.text.trim() : '';
    const stopReason = typeof p.stop_reason === 'string' ? p.stop_reason : undefined;
    const noSpeech = p.no_speech === true || text.length === 0;

    if (noSpeech) {
      this.emit('speech.no_speech', {
        utterance_id: utteranceId,
        stop_reason: normNoSpeechReason(stopReason),
        duration_ms: intOrUndef(p.audio_ms),
      });
      return;
    }

    // 被中断 / 静音收尾的一轮，即使已经攒出了部分文本，也**不是**「听到了一句话」。
    // robotd 在这些终态里用 stop_reason 说明原因（`cancelled` / `muted` / `barge_in` …），
    // 而契约的 utterance_heard.stop_reason 只允许 silence/endpoint/max_seconds/cancelled，
    // 不能直接透传。这里落成 no_speech：如实记「这一轮没拿到可用的一句话」，
    // 不把它伪装成一次成功的听音。
    if (isInterrupted(stopReason)) {
      this.emit('speech.no_speech', {
        utterance_id: utteranceId,
        stop_reason: 'cancelled',
        duration_ms: intOrUndef(p.audio_ms),
      });
      this.hooks.log?.('听音被中断，部分文本不作为一句话记录', {
        utterance_id: utteranceId,
        stop_reason: stopReason,
        chars: text.length,
      });
      return;
    }

    this.emit('speech.utterance_heard', {
      utterance_id: utteranceId,
      excerpt: excerpt(text),
      chars: text.length,
      duration_ms: intOrUndef(p.audio_ms),
      stop_reason: normHeardReason(stopReason),
      route_hint: typeof p.route_hint === 'string' ? p.route_hint : undefined,
      // 可选：上游有说话人分段时才带。空串/非字符串一律省略——契约要求「未实现时省略」，
      // 这里不做编号分配，只把已有事实原样带过去。
      speaker_id: typeof p.speaker_id === 'string' && p.speaker_id ? p.speaker_id : undefined,
    });

    const info = this.utteranceStarts.get(utteranceId);
    const echo = info
      ? info.during_tts || (info.aec_erle_db !== null && info.aec_erle_db < ECHO_ERLE_MAX_DB)
      : false;
    this.utteranceStarts.delete(utteranceId);
    this.utteranceContexts.set(utteranceId, {
      started_at: info?.started_at,
      echo,
      speaker_id: typeof p.speaker_id === 'string' && p.speaker_id ? p.speaker_id : undefined,
    });
    if (this.utteranceContexts.size > 200) {
      const first = this.utteranceContexts.keys().next().value;
      if (first !== undefined) this.utteranceContexts.delete(first);
    }
  }

  /**
   * robotd 本地路由判定为复杂的请求才进入 run。`speech.final` 仍是音频审计事实，
   * 但不直接触发 agentd 的语音 run；简单移动和 Safety Word 已经在 robotd 内完成。
   */
  private onCognitiveRequest(p: Record<string, unknown>): void {
    const utteranceId = typeof p.utterance_id === 'string' ? p.utterance_id : '';
    const text = typeof p.text === 'string' ? p.text.trim() : '';
    const ctx = (p.context ?? {}) as Record<string, unknown>;
    if (!utteranceId || !text) {
      this.hooks.log?.('忽略缺少 utterance_id/text 的 cognitive.request', {
        utterance_id: utteranceId,
        text_len: text.length,
      });
      return;
    }
    // 防御 #88：被 barge_in / cancelled / muted 收尾的一轮，即使 robotd 那边漏发，
    // 也不能借 cognitive.request 重新进入 run。robotd 已在路由层拦住中断 final，
    // 这里是事件桥侧的第二道闸。
    const stopReason = typeof ctx.stop_reason === 'string' ? ctx.stop_reason : undefined;
    if (isInterrupted(stopReason)) {
      this.utteranceContexts.delete(utteranceId);
      this.hooks.log?.('被中断的一轮不作为认知请求提交', {
        utterance_id: utteranceId,
        stop_reason: stopReason,
      });
      return;
    }
    const info = this.utteranceContexts.get(utteranceId);
    this.utteranceContexts.delete(utteranceId);
    this.hooks.onUtteranceHeard?.({
      utterance_id: utteranceId,
      text,
      stop_reason: stopReason,
      started_at: info?.started_at,
      echo: info?.echo ?? false,
      speaker_id: info?.speaker_id,
    });
  }

  // ---------------------------------------------------------------- 人物观测
  private onPersonAppeared(p: Record<string, unknown>): void {
    const trackId = typeof p.track_id === 'string' ? p.track_id : '';
    const bbox = validBbox(p.bbox);
    const firstSeenAt = typeof p.first_seen_at === 'string' ? p.first_seen_at : '';
    if (!trackId || !bbox || !firstSeenAt) {
      this.hooks.log?.('忽略字段不完整的 person.appeared', {
        track_id: trackId || undefined,
        has_bbox: Boolean(bbox),
        has_first_seen_at: Boolean(firstSeenAt),
      });
      return;
    }
    // 先登记活体再写事件：即使事件因频率/存储原因没落库，安全侧的「这条 track 活着」
    // 也不该因为审计写入失败而变成「从未出现过」。反过来，track 丢失时先删绑定再写事件。
    this.targets?.trackAppeared(trackId, firstSeenAt);
    this.emit('person.appeared', { track_id: trackId, bbox, first_seen_at: firstSeenAt });
  }

  private onPersonMoved(p: Record<string, unknown>): void {
    const trackId = typeof p.track_id === 'string' ? p.track_id : '';
    const bbox = validBbox(p.bbox);
    if (!trackId || !bbox) {
      this.hooks.log?.('忽略字段不完整的 person.moved', {
        track_id: trackId || undefined,
        has_bbox: Boolean(bbox),
      });
      return;
    }
    this.targets?.trackMoved(trackId);
    // 降频由 EventLog 按契约的 rate_limit 执行；桥不做二次限流。
    this.emit('person.moved', { track_id: trackId, bbox });
  }

  private onPersonLost(p: Record<string, unknown>): void {
    const trackId = typeof p.track_id === 'string' ? p.track_id : '';
    if (!trackId) {
      this.hooks.log?.('忽略缺 track_id 的 person.lost', {});
      return;
    }
    // 绑定必须立即失效，不能等事件写入成功。这一步是安全侧优先。
    this.targets?.trackLost(trackId);
    const lastSeenAt = typeof p.last_seen_at === 'string' ? p.last_seen_at : '';
    if (!lastSeenAt) {
      this.hooks.log?.('person.lost 缺 last_seen_at，绑定已失效但不写事件', { track_id: trackId });
      return;
    }
    this.emit('person.lost', { track_id: trackId, last_seen_at: lastSeenAt });
  }

  // ---------------------------------------------------------------- 可用性
  private setAudioAvailable(available: boolean, detail: string): void {
    if (this.audioAvailable === available) return;
    this.audioAvailable = available;
    if (available) {
      this.emit('speech.audio_recovered', { bridge: detail });
    } else {
      this.emit('speech.audio_unavailable', { detail, bridge: 'lost' });
    }
  }

  /**
   * 把待播报文本与任务关联起来。
   *
   * 由发出播报请求的入口在请求前调用——事件里只有 task_id/response_id，
   * 没有文本（robotd 不回显），所以要在这里留底。
   */
  noteSpeak(taskId: string, text: string, runId?: string): void {
    this.pendingSpeak.set(taskId, excerpt(text));
    if (runId) {
      this.taskRun.set(taskId, runId);
      if (this.taskRun.size > 200) {
        const first = this.taskRun.keys().next().value;
        if (first !== undefined) this.taskRun.delete(first);
      }
    }
    // 防止长会话无限增长
    if (this.pendingSpeak.size > 200) {
      const first = this.pendingSpeak.keys().next().value;
      if (first !== undefined) this.pendingSpeak.delete(first);
    }
  }

  // ---------------------------------------------------------------- 写库
  private emit(type: string, params: Record<string, unknown>, runId?: string | null): void {
    if (!this.events.isRegistered(type)) {
      this.hooks.log?.('未登记的事件类型，拒绝写入', { type });
      return;
    }
    // 去掉 undefined：compactJson 会把它们写成 null，污染 payload
    const clean: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined) clean[k] = v;
    }
    this.events.emitStandalone({
      type,
      source: 'robotd',
      ...(runId ? { run_id: runId } : {}),
      params: clean,
    });
  }
}

// ---------------------------------------------------------------- 小工具
function excerpt(text: string): string {
  const one = text.replace(/\s+/g, ' ').trim();
  return one.length <= EXCERPT_MAX ? one : `${one.slice(0, EXCERPT_MAX)}…`;
}

/** 契约要求 bbox 的四个数值字段齐全；缺一不可当成一次观测。 */
function validBbox(value: unknown): Record<string, number> | null {
  if (typeof value !== 'object' || value === null) return null;
  const bbox = value as Record<string, unknown>;
  for (const key of ['x', 'y', 'width', 'height']) {
    if (typeof bbox[key] !== 'number' || !Number.isFinite(bbox[key] as number)) return null;
  }
  return {
    x: bbox.x as number,
    y: bbox.y as number,
    width: bbox.width as number,
    height: bbox.height as number,
  };
}

function int(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? Math.trunc(v) : 0;
}

function intOrUndef(v: unknown): number | undefined {
  return typeof v === 'number' && Number.isFinite(v) ? Math.trunc(v) : undefined;
}

/** `played` 要保留「缺失」与「明确为 0」的区别。 */
function playedValue(v: unknown): number | undefined {
  if (v === false) return 0;
  return typeof v === 'number' && Number.isFinite(v) ? Math.trunc(v) : undefined;
}

function normNoSpeechReason(reason?: string): string {
  switch (reason) {
    case 'silence':
    case 'empty':
    case 'cancelled':
    case 'bridge_exit':
      return reason;
    default:
      return 'silence';
  }
}

/** `speech.ignored` 的枚举。`speaking` 由 V06 使用，本轮只接受、不产生。 */
function normIgnoredReason(reason: unknown): 'busy' | 'echo' | 'empty' | 'speaking' | undefined {
  switch (reason) {
    case 'busy':
    case 'echo':
    case 'empty':
    case 'speaking':
      return reason;
    default:
      return undefined;
  }
}

function normHeardReason(reason?: string): string | undefined {
  // 契约 utterance_heard.stop_reason 的枚举：silence / endpoint / max_seconds / cancelled。
  // 中断类终态已在 onFinal 里提前分流，走不到这里。
  switch (reason) {
    case 'silence':
    case 'endpoint':
    case 'max_seconds':
    case 'cancelled':
      return reason;
    default:
      return undefined;
  }
}

/** 这一轮是否属于「被外部终止」而非「正常说完 / 无人说话」。 */
function isInterrupted(reason?: string): boolean {
  switch (reason) {
    case 'cancelled':
    case 'muted':
    case 'interrupted':
    case 'barge_in':
    case 'user_cancel':
    case 'bridge_exit':
      return true;
    default:
      return false;
  }
}

function normCancelReason(reason: unknown): string {
  const r = String(reason ?? '');
  switch (r) {
    case 'barge_in':
    case 'user_cancel':
    case 'interrupted':
    case 'bridge_exit':
    case 'muted':
    case 'stop':
    case 'requested':
      return r;
    default:
      return 'interrupted';
  }
}
