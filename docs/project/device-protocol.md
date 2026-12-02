---
title: Device Protocol
type: project
status: current
verified:
  against: cd305f6684ee96b32a6148593bef384b77feac8d
  at: 2026-12-02
---

# Device Protocol

The transport target is USB CDC JSON-Lines. Its semantic boundary is documented
in the canonical
[communication design](https://github.com/tq02ksu/persona/blob/main/projects/wallyd/design/communication-protocol.md),
with the MicroPython implementation in
[firmware/robot_server_v2.py](../../firmware/robot_server_v2.py).

Key protocol properties:

- one JSON object per line, with request IDs echoed by the board;
- a versioned `hello` handshake reporting firmware, capabilities, limits, and
  calibration metadata;
- continuous `velocity` messages while motion is intended, with a board-side
  watchdog stop;
- idempotent, preempting `stop` that remains available without the agent; a
  successful write is only `requested`, and a stop without a request id has no
  matching board reply, so it must never become `confirmed`;
- explicit errors for busy, range, state, firmware mismatch, and hardware faults;
- no silent success when a requested capability is unavailable.
- target motion fields are explicitly device-facing steps and step rates;
  user-facing `distance_m` / `speed_mps` are converted in the robotd Device
  Adapter. Mixed units in the current v2 prototype must not become the final
  contract.

## Motion facts carry the request id of the command that started them

Firmware `poc-2.2` (and later) attaches the originating command's request id to
every motion fact derived from that command — `motion.done`, `motion.aborted`,
`motion.progress`:

```text
{"ev":"motion.done","id":7,"steps":2400}
{"ev":"motion.aborted","id":7,"reason":"stop"}
```

`id` is the id of the `move`/`rotate` command that started that motion round —
not the id of the `stop` that interrupted it. When a round was started by a
frame with no id, the field is **omitted**, never written as `null`: "no id" and
"id is null" must stay distinguishable.

This is not a new protocol version. `PROTO` remains `2`; the field already
exists in the command direction and is now extended into the facts derived from
it. A host must keep working against firmware that omits it, so the omission is
a **degradation, not a peer** of the labelled form:

- labelled fact, matching id — attributed to that round (`attribution: exact`);
- labelled fact, id of an already-finished round — attributed to *that* round and
  handed to Task Executive, which ignores it under `first_terminal_wins`
  (`attribution: late`);
- unlabelled fact with exactly one running round — attributed to it
  (`attribution: inferred`);
- unlabelled fact with zero or several running rounds, or an id that matches
  nothing — **dropped and recorded** in `SerialMotion.attribution` with
  `consumed: false`.

Why it matters: with no id in the push, the receiver can only pick "the most
recent round". Two interleaved rounds then let round A's terminal fact complete
round B, which is how a task reaches `lifecycle=completed` without having moved
(GH-98). Dropping an unattributable fact loses a log line; guessing produces a
false success.

TB6600 inputs in the adopted hardware revision require a low-or-high-impedance
two-state discipline. Driving them to 3.3 V is not a safe inactive state. See
[stepper-wiring.md](../stepper-wiring.md).

The wire protocol contract is not yet complete. Do not treat planned commands as
implemented until firmware, robotd, and contract tests agree.
