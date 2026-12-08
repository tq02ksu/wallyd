---
title: Device Protocol
type: project
status: current
verified:
  against: 3846ac3df04d2a23290dd6c5ade56a67435e2870
  at: 2026-12-02
---

# Device Protocol

The transport target is USB CDC JSON-Lines. Its semantic boundary is documented
in the canonical
[communication design](https://github.com/tq02ksu/persona/blob/main/projects/wallyd/design/communication-protocol.md),
with the MicroPython implementation in
[firmware/robot_server_v2.py](../../firmware/robot_server_v2.py). The `_v2` in
that filename is historical (it is the second firmware generation); the wire
version it now speaks is `PROTO = 3`.

Key protocol properties:

- one JSON object per line, with request IDs echoed by the board — in replies and
  in the motion facts derived from the command (see below);
- a `hello` handshake reporting firmware, capabilities, limits, and calibration
  metadata — **no protocol negotiation**: the build string it carries is for
  traceability only and never gates startup (GH-112);
- continuous `velocity` messages while motion is intended, with a board-side
  watchdog stop;
- idempotent, preempting `stop` that remains available without the agent; a
  successful write is only `requested`, and a stop without a request id has no
  matching board reply, so it must never become `confirmed`;
- explicit errors for busy, range, state, firmware mismatch, and hardware faults;
- no silent success when a requested capability is unavailable.
- target motion fields are explicitly device-facing steps and step rates;
  user-facing `distance_m` / `speed_mps` are converted in the robotd Device
  Adapter. Mixed units in the current prototype must not become the final
  contract.

## Motion facts carry the request id of the command that started them

Wire protocol v3 (`PROTO = 3`, firmware `poc-2.3` and later) attaches the
originating command's request id to every motion fact derived from that command —
`motion.done`, `motion.aborted`, `motion.progress`:

```text
{"ev":"motion.done","id":7,"steps":2400}
{"ev":"motion.aborted","id":7,"reason":"stop"}
```

`id` is the id of the `move`/`rotate` command that started that motion round —
not the id of the `stop` that interrupted it. When a round was started by a frame
with no id (a command typed into a serial terminal, which `ok()` never answers),
the field is **omitted**, never written as `null`: "no id" and "id is null" must
stay distinguishable.

### No compatibility layer, on purpose

The board, the firmware, and robotd live in this repository, and flashing is a
manual attended operation: `firmware/upload_v2.py` writes the firmware over the
raw REPL as `main.py`, and one serial port has exactly one owner, so flashing
always stops robotd. There is no second board, no OTA, and no unattended
rollout. **A host newer than the board (or the reverse) is not a state this
system needs to survive**, and it is not a state the startup path can detect
usefully: comparing version strings only tells you that someone forgot to flash,
not whether the shapes actually match.

So there is no runtime protocol negotiation at all (GH-112). `hello` takes no
version argument, the firmware does not reject a caller for its version, and
robotd does not compare the `proto` string in the reply — `PROTO` / `FW` are
build identifiers used for logs, `/v1/health`, and bug reports. One firmware,
one event contract, one wire shape; the receiver degrades on *bad input*, not on
a version number. A fact without an id is a violation rather than a legacy
shape. The receiver's rules:

- id matching a running round — attributed to it (`attribution: exact`);
- id matching an already-finished round — attributed to *that* round and handed
  to Task Executive, which ignores it under `first_terminal_wins`
  (`attribution: late`);
- no id at all (`unlabelled`), or an id that matches nothing (`unknown_id`) —
  **dropped and recorded** in `SerialMotion.attribution` with `consumed: false`.

There is deliberately no "attribute it to the most recent round" fallback, and
no "infer it because only one round is running" fallback. With no id in the push
the receiver can only pick the most recent round; two interleaved rounds then
let round A's terminal fact complete round B, which is how a task reaches
`lifecycle=completed` without having moved (GH-98). Dropping an unattributable
fact loses a log line; guessing produces a false success.

The v1/v2 form of this page — `{"ev":"motion.done","steps":[...],"ts":...}` with
no id — is preserved in
[archive/communication-protocol.md](../archive/communication-protocol.md) and is
not accepted by v3 receivers.

TB6600 inputs in the adopted hardware revision require a low-or-high-impedance
two-state discipline. Driving them to 3.3 V is not a safe inactive state. See
[stepper-wiring.md](../stepper-wiring.md).

The wire protocol contract is not yet complete. Do not treat planned commands as
implemented until firmware, robotd, and contract tests agree.
