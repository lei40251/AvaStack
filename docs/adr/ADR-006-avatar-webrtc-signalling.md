# ADR-006: Internal Avatar WebRTC signalling RPC

Status: Accepted as an M0 contract clarification

## Context

The captured specification requires `POST /api/v1/sessions/{id}/webrtc/offer`
to forward SDP to the Avatar Worker bound to that Session. Its illustrative
`AvatarWorkerService` omitted the corresponding internal RPC. Gateway may not
use ordinary load balancing or invent an undocumented HTTP endpoint.

## Decision

Add unary `NegotiateWebRtc` to `AvatarWorkerService`. The request carries the
Session and Avatar Session identifiers, SDP type/body, and explicit
`ice_restart`. It is routed to the already bound Worker endpoint. SDP remains
sensitive and is never logged or stored in Session Directory.

LiveKit profiles reject this RPC with `FAILED_PRECONDITION`; their SDK owns
trickle ICE and reconnect behavior.

