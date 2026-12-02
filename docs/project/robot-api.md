---
title: Robot API
type: project
status: current
verified:
  against: aefad4a6d7c7258e8127dd38c2b9ce6d4237c581
  at: 2026-12-02
---

# Robot API

The machine-readable contracts remain the source of truth for implemented
transport shapes:

- [robotd OpenAPI](../../contracts/openapi.yaml)
- [agentd OpenAPI](../../agentd/contracts/openapi.yaml)
- [robotd events](../../contracts/events.json)
- [agentd events](../../agentd/contracts/events.json)

Generated clients and machine schemas under `contracts/generated/` and
`agentd/contracts/generated/` must stay in sync with their owning contracts;
manual edits to generated files are rejected by the contract gate.

Only explicitly curated semantic robot capabilities belong on the agent-facing
surface. The target is a narrow `robot-mcp` facade containing Action-style task
tools, read-only Service queries, and filtered State/Event. Serial ports, GPIO,
PWM, TB6600 timing, ENA state, calibration writes, firmware flashing, and
internal module RPCs must never become agent tools.

`robotd` exclusively owns microphone/live audio, AEC/VAD, ASR, Utterance events,
Safety Word, TTS playback and deterministic short-command routing. Safety Word
runs in parallel with ASR and does not wait for `speech.final`. Simple known
commands stay local. Only complex text/context requests are forwarded to agentd;
baseline requests contain no live audio or microphone PCM. Codex audio capability
availability is not a WALLY dependency and Codex never owns the microphone.
The forwarded event is `cognitive.request {request_id, utterance_id, text,
context}`; `speech.final` remains an audio fact and is not itself an execution
command in agentd. See [GH-88](../design/GH-88.md) for the local detection and
routing decisions.

The existing OpenAPI-derived tool generator is an implementation aid, not a rule
that every route or internal module becomes an agent tool. New tools must be
added to the curated schema deliberately.

Normal robot tasks do not use per-action human approval or one-time
authorization. `stop` is an independent Safety Stop path. Development-time
hardware operation still requires explicit human authorization under
`AGENTS.md`.

The canonical task semantics are:

```text
submitTask(goal) -> TaskHandle
getTask(task_id)
onTaskFeedback(task_id, callback)
waitTask(task_id) -> TaskResult
cancelTask(task_id)
```

`TaskResult` separates lifecycle, `goal_achieved`, and completion evidence.
Complete architecture and ADR-0014/0016/0019 live in
[`projects/wallyd`](https://github.com/tq02ksu/persona/tree/main/projects/wallyd/design).

The machine-readable `submitTask` contract is `POST /v1/tasks` (`task_submit`). It
accepts only SI-named fields: `distance_m` (metres) and optional `speed_mps`
(metres/second); the unitless `distance` field is rejected. The contract fixes
units and direction only. GH-87's Runtime Guard enforces a provisional,
configurable software envelope at the execution boundary (see
[`docs/design/GH-87.md`](../design/GH-87.md)); numeric bounds and a default speed
stay out of the machine-readable contract until a first-hand source exists.
`speed_mps > 0` is declared as `minimum: 0` plus the
`x-positive` extension: this file is OpenAPI 3.0, whose boolean
`exclusiveMinimum` the repo's draft-07-based validator rejects, and numeric
`exclusiveMinimum` is not valid 3.0. Contract tests and the handler execute the
extension. HTTP 200 returns a
`TaskHandle` containing only `task_id`; it means accepted, not started and not
at the goal. `Task.episode` projects the ActionEpisode and `Task.result` carries
`TaskResult {lifecycle, goal_achieved, evidence}`. The episode is visible from
the moment the action starts (`finished_at` / `outcome` stay null while it is
open), so progress events can be tied to the same `episode_id`; only `result`
is terminal-only. `TaskResult` policy
(`x-task-result-policy`) requires `sensor_verified` evidence for any non-null
`goal_achieved` (both `true` and `false`); a `motion.done` board report yields
`{lifecycle: completed, goal_achieved: null, evidence: board_reported}` only
while the task is still running. Terminal states win: a late `motion.done` or
`motion.aborted` never rewrites a cancelled, failed, or completed task.
A safety stop closes the task with state `cancelled` but
`TaskResult.lifecycle: interrupted`, and the same interrupted outcome closes the
`ActionEpisode`; the mapping is machine-readable in
`TaskResult.x-task-result-policy.cancelled_state_lifecycle`. `task.*` event
`reason` values are contract stable codes: internal causes (safety-stop cause,
audio bridge exit, `engine_error`, `audio_unavailable`) are mapped by
`event_reason_mapping` before they reach an event, while the raw cause stays on
`TaskResult.reason` and `ActionEpisode.reason`.
`contracts/events.json.stop_confirmation` defines stop confirmation: serial write
success is at most `requested`, and a stop without a request id can never become
`confirmed`. Since #86, `task_submit` creates the `RobotTask` and `ActionEpisode`
and consumes `motion.done` / `motion.aborted` in the Task Executive. Since #89,
the non-sim path uses a serial Device Adapter: it owns the port, reads
`hello.steps_per_m`, converts `distance_m` to board steps, sends `velocity`
heartbeats while motion is intended, and routes board facts back through the
Task Executive. Serial open failure is visible in `health.device_error` and
`device.changed` and returns `503/E_UNAVAILABLE`; without a Motion port the route
returns `503/E_UNAVAILABLE`. Real-hardware timing and calibration evidence remain
in #80/#51. The route stays excluded from the curated Codex tool surface with
`x-mcp-exclude`.

No new API is considered available until the owning machine-readable contract,
the curated agent tool schema (when exposed to Codex), implementation behavior,
events, and generated types agree.
