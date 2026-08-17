# XAvatar Next

`xavatar-next` is a clean-room implementation of the private, real-time avatar
architecture captured under `docs/specification/architecture/`.

The former `xavatar` repository is a factual reference only. Its application
code, configuration, assets, and runtime behavior are not imported by this
project. `TEST-ARC-001` enforces that boundary.

## Current milestone

- M0: contract freeze and generated API baseline — implemented and verified.
- M1: no-GPU, protocol-compatible mock services on Windows + WSL2 — implemented
  and verified.
- M2-M4: blocked until model, hardware, licence, production identity, capacity,
  and data-retention decisions have evidence-backed ADRs.

## Stable commands

```bash
make doctor
make bootstrap-dev
make api-lint
make api-generate
make test-unit
make test-contract
make test-integration
make doctor-media
make check
```

The process supervisor implements `dev-mock`, `dev-livekit-mock`, `dev-status`,
`dev-logs`, `dev-stop`, and confirmation-gated `dev-reset`. It starts Valkey
through Docker Compose and each application as an independent WSL process.
The LiveKit profile also runs a pinned native WSL LiveKit server so ICE media
uses the WSL network directly instead of Docker Desktop UDP NAT.

The current M1 implementation includes independent gRPC processes for the
Scheduler, Redis-backed Directory, Orchestrator, deterministic ASR/LLM/TTS/
Voice Conversion services, the Test Avatar Worker, and the FastAPI Gateway.
Loopback integration tests verify formal HTTP/gRPC boundaries, both text
pipelines (`BYPASS→TTS` and `LLM_CHAT→LLM→TTS`), final PCM delivery to Avatar,
and a real local aiortc ICE/DTLS/SRTP exchange with deterministic audio/video.
Docker/Valkey lifecycle, live-process text/action idempotency, original-audio
return, continuous Voice Conversion, live ASR→LLM→TTS with sub-300 ms interrupt
flush, and LiveKit controller/viewer/transfer/media/cleanup are verified.

`UV_CACHE_DIR` defaults to `.uv-cache` so development never requires writing to
a global cache. The supported runtime is Python 3.12; newer Python versions may
be used only for contract-only tooling when all tests pass.

The default profile is `config/profiles/dev-wsl-mock.yaml`. It starts only test
providers and explicitly disables public model APIs, real model weights, GPU,
recording, TURN, SIP, and the optional external-audio bridge.

Development Valkey is published on `127.0.0.1:16379` (container port `6379`) to
avoid collisions with Windows-side software. After `make dev-mock`, run
`make test-smoke` for a live-process Session/WebRTC/text/SSE/action/close check,
`make test-live-audio` for passthrough/Voice Conversion, or open
`http://localhost:5173` in the Windows browser for the local console.
The console includes dependency-aware service health with latency and automatic
refresh, Session/media diagnostics, Pipeline controls, text/action/interrupt
commands, viewer-token creation for LiveKit, SSE filtering, and event export.

For the LiveKit profile, install the locked browser dependency once with
`pnpm --dir web install --frozen-lockfile`, run `make dev-livekit-mock`, then run
`make test-livekit-smoke` or use the same console URL.

## Repository rules

- Public HTTP is defined only in `api/openapi/gateway-v1.yaml`.
- Cross-process RPC is defined only in `api/proto/xavatar/v1/`.
- Generated files are never edited manually.
- Gateway and Orchestrator never load model weights.
- Mock services remain independent processes and may not import one another.
- Every queue is bounded and every background task has an owner and shutdown
  path.

See `docs/requirements-traceability.md` for the requirement-to-test baseline.
For repository migration or a fresh Codex task, start with `AGENTS.md` and
`docs/HANDOFF.md`; together they preserve the implementation rules, verified
state, known limitations, setup sequence, and continuation prompt.
