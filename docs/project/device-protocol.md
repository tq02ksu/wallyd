---
title: Device Protocol
type: project
status: current
verified:
  against: 8d844801cc38c9817598949b595e5709f83bcebf
  at: 2026-12-02
---

# Device Protocol

The transport is USB CDC JSON-Lines. Its semantic boundary is documented in the
canonical
[communication design](https://github.com/tq02ksu/persona/blob/main/projects/wallyd/design/communication-protocol.md).
The MicroPython implementation is
[firmware/robot_server_v2.py](../../firmware/robot_server_v2.py); the machine-readable
wire event schema is [`contracts/board-wire.json`](../../contracts/board-wire.json).
The `_v2` filename is historical; the wire version is `PROTO = 4`.

## One connection, three frame forms

- request: `{"id":7,"op":"move","args":{...}}`;
- reply: `{"id":7,"ok":true,"data":{...}}` or `{"id":7,"ok":false,"err":{...}}`;
- board event: `{"ev":"board.motion.done","command_id":7,"steps":2400}`.

`id` is the request/reply correlation key. It is not reused as a public event id.
Motion facts use `command_id` to name the command that started that motion round.
`stop` remains an idempotent, preempting notification; its write is not proof of
physical standstill.

## Board events are private facts, not host events

The board owns six `board.*` facts:

| Wire event | Meaning | Host handling |
| --- | --- | --- |
| `board.motion.done` | command's planned pulse phase ended | `SerialMotion` adds `task_id`/`episode_id` and publishes public `motion.done` with `evidence=board_reported` |
| `board.motion.aborted` | command stopped/aborted | `SerialMotion` publishes public `motion.aborted` |
| `board.motion.progress` | open-loop fraction of commanded steps | recorded by `SerialMotion`; not a physical-progress or completion claim |
| `board.boot` | firmware boot facts | recorded by `robotd` diagnostics; not a public event |
| `board.ena.changed` | ENA engaged/released | recorded by `robotd` diagnostics; not a public event |
| `board.ena.release_scheduled` | delayed ENA release scheduled | recorded by `robotd` diagnostics; not a public event |

These names never enter `contracts/events.json` or `EventKernel.emit`. The board
does not know `task_id`, `episode_id`, `speech.*`, `task.*`, or other host
vocabulary. The adapter performs one-way translation from device facts to public
events.

`hello` reports both `proto` and the exact `events` array. `robotd` compares the
set with `contracts/board-wire.json`; a missing, extra, malformed, or unregistered
board event fails startup/`hello`. Unknown fields inside a board event also reject
that whole frame and are logged. There is no guessed compatibility.

## Motion fact attribution

For `board.motion.done`, `board.motion.aborted`, and `board.motion.progress`, the
firmware includes the originating command's `command_id` whenever the command had
one:

```text
{"ev":"board.motion.done","command_id":7,"steps":2400}
{"ev":"board.motion.aborted","command_id":7,"reason":"stop"}
```

The receiver's rules are unchanged in principle:

- a `command_id` matching a running round is `attribution: exact`;
- one matching an already-finished round is `late`, handed to Task Executive
  which applies `first_terminal_wins`;
- no `command_id` (`unlabelled`) or an unknown id is dropped and recorded in
  `SerialMotion.attribution` with `consumed: false`.

There is no "most recent round" fallback. A fact without provenance is less
harmful than a fact attributed to the wrong task.

## Compatibility boundary

The board, firmware, and `robotd` live in this repository. Flashing is an
attended operation over the raw REPL, with exactly one serial owner, and `hello`
rejects a newer/older side. A compatibility window would therefore be code that
can never be exercised. Protocol and event-set equality are deliberate; a
partial flash fails loudly instead of silently mixing vocabularies.

The v1/v2 page shape is preserved only in
[archive/communication-protocol.md](../archive/communication-protocol.md) and is
not accepted by v4 receivers.

TB6600 inputs in the adopted hardware revision require the low-or-high-impedance
two-state discipline. Driving them to 3.3 V is not a safe inactive state. See
[stepper-wiring.md](../stepper-wiring.md).

The wire protocol is not fully complete: commands, calibration, and diagnostics
are still narrower than the eventual device runtime. A planned field or command
is not implemented until firmware, `robotd`, and contract tests agree.
