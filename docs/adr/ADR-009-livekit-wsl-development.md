# ADR-009: Run the development LiveKit server natively in WSL

Status: Accepted for M1 development

## Context

LiveKit signalling through a Docker Desktop container works from WSL and
Windows, but UDP ICE candidates advertised from that container do not provide
a reliable host path for Avatar media. The default aiortc profile does not need
LiveKit and must remain independent.

## Decision

`dev-wsl-livekit-mock` extracts the `livekit-server` binary from the pinned
`livekit/livekit-server:v1.13.1` image and runs it as a supervised WSL process.
The generated, ignored configuration advertises the detected WSL address and
loopback candidate. API credentials are generated locally, stored under
`.local/secrets` with mode `0600`, and passed only to Gateway, Avatar, and the
server. Valkey and the static web server remain in Docker Compose.

The profile uses the locked Python LiveKit SDK and browser `livekit-client`
dependency. Controller and Avatar tokens are short lived and scoped to one
Room; viewers cannot publish. Issuing a new controller token preserves the
single controller identity, so joining it replaces the previous controller.

## Consequences

Development has a reproducible LiveKit signalling and media path across WSL
and Windows without relying on Docker Desktop UDP NAT. This is a development
decision only; production topology, TURN, recording, and egress remain deferred.
