# Requirements traceability

This table starts the machine-checkable M0/M1 trace. Evidence paths are updated
only after the named command passes.

| Requirement | Contract/state | Implementation | Test | Evidence |
| --- | --- | --- | --- | --- |
| FR-001 | Gateway Session API | `services/gateway` | live-process Smoke | create/query/close passes through running services |
| FR-003 | Turn pipeline | `services/orchestrator` | text/live E2E | BYPASS/TTS, LLM/TTS, passthrough, VC and live ASR→LLM→TTS pass |
| FR-008 | generation/Interrupt | Orc + Avatar + Directory | TEST-E2E-003 | cancel, downstream flush, generation persistence and sub-300 ms acknowledgement pass |
| FR-009 | lease Scope | Scheduler | TEST-CT-002 | unit tests pass |
| FR-010 | SessionRecord CAS | Directory | TEST-CT-003 + Smoke | memory CAS, Redis codec and live Redis tombstone pass |
| FR-013 | no-GPU profile | supervisor/config | TEST-DEV-001/002/005 | Docker/Valkey start, idempotent start and clean stop pass |
| FR-019 | clean-room boundary | repository audit | TEST-ARC-001 | clean-room tests pass |
| FR-020 | controller/viewer | Gateway + LiveKit adapter | TEST-E2E-010 | scoped JWT, viewer publish denial, authorized controller replacement and Room cleanup pass |
| FR-022 | SSE events | Gateway | TEST-CT-013 | bounded replay, race-free subscription, heartbeat and live completion pass |
| FR-032 | immutable PipelineSpec | common/Gateway | TEST-CT-020 | unit/contract tests pass |
| FR-033 | voice conversion source | VC + Avatar | TEST-CT-021/E2E-016 | continuous gRPC stream and non-silent WebRTC output pass |
| FR-035 | AvatarAction | Gateway + Avatar | TEST-CT-023/E2E-018 | whitelist, priority, idempotency and accepted/completed E2E pass |
