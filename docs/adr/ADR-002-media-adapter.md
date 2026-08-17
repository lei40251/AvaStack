# ADR-002: MediaAdapter selected at startup

Status: Accepted for M0/M1

## Decision

An Avatar Worker receives exactly one MediaAdapter from the deployment
composition root. `dev-wsl-mock` selects aiortc; the mutually exclusive
`dev-wsl-livekit-mock` profile selects LiveKit. A Session cannot select or
switch the adapter.

## Consequences

Media-specific branches stay outside the business state machine. The M1 test
engine and both adapters share contract tests. LiveKit, Egress, TURN, SIP, and
recording are absent from the default profile.

