# ADR-008: Orchestrator owns conversation events and live-ASR lifetime

Status: Accepted for M1

## Context

Gateway command streams are short lived, while media input and browser SSE
subscriptions live for the Session. Coupling turn execution to an HTTP request
would lose terminal events after the command response and make interrupt
behaviour dependent on connection lifetime.

## Decision

Orchestrator owns one bounded event log and active turn task per Session.
Gateway subscribes with a separate server-streaming RPC and translates the
formal events to SSE. Live audio is normalized by Avatar to 16 kHz mono,
20 ms PCM and sent to Orchestrator, which owns the STREAM-scoped ASR lease.

Client event IDs claim downstream side effects atomically. Replays return an
acknowledgement without starting another model call, Avatar action, generation,
or lease. Interrupt cancels the active task, flushes Avatar output, increments
the authoritative generation, and Gateway persists that generation in the
Directory with compare-and-set retry.

## Consequences

Command RPC lifetime no longer owns work. Event replay is bounded and the
condition-variable subscription cannot miss a publish between checking and
waiting. Every task and lease has an explicit owner and cleanup path.
