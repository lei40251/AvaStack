# XAvatar Next project handoff

Last updated: 2026-08-17

This is the continuity document for moving the repository or opening it in a
new Codex task. It summarizes implemented reality; the architecture sources
and ADRs remain authoritative when details conflict.

## Mission and boundary

`xavatar-next` is a new private real-time avatar platform implemented from the
design corpus in `docs/specification/architecture/`. It is intentionally not a
refactor or code migration from the former `xavatar` project. The old project
may be consulted only for facts, never used as a code, configuration, asset, or
runtime template.

## Current milestone

- M0 contract freeze and generated API baseline: complete.
- M1 Windows + WSL2 no-GPU mock platform: complete and automated tests pass.
- M2-M4: not started. Real model selection, hardware, licensing, production
  identity, capacity, retention, TURN, recording, and deployment decisions
  require evidence-backed ADRs first.

## Implemented system

| Component | Responsibility | Development endpoint |
| --- | --- | --- |
| Web console | Health, Session/media controls, events and diagnostics | `127.0.0.1:5173` |
| FastAPI Gateway | Public HTTP, auth boundary, SSE and media signalling | `127.0.0.1:8080` |
| Orchestrator | Turns, generation, events, ASR/model flow and cancellation | `127.0.0.1:50051` |
| Static Scheduler | Session/Stream/Task resource leases | `127.0.0.1:50052` |
| Session Directory | Redis-backed public Session state and CAS | `127.0.0.1:50053` |
| ASR mock | Streaming 16 kHz PCM, VAD and deterministic transcripts | `127.0.0.1:50101` |
| LLM mock | Deterministic streaming generation | `127.0.0.1:50102` |
| TTS mock | Deterministic 24 kHz PCM synthesis | `127.0.0.1:50103` |
| Test Avatar | aiortc/LiveKit media, audio routing and actions | `127.0.0.1:50104` |
| Voice Conversion mock | Continuous deterministic PCM conversion | `127.0.0.1:50105` |
| Valkey | Development realtime state | `127.0.0.1:16379` |
| LiveKit, optional | Room signalling and RTC for LiveKit profile | `127.0.0.1:7880` |

Every Python service is a separate process. The eight internal application
services expose the standard gRPC Health service; Gateway exposes `/livez`, a
dependency-aware `/readyz`, `/metrics`, and authenticated aggregate health at
`GET /api/v1/dev/health`.

## Profiles and media flow

### `dev-wsl-mock`

Avatar uses aiortc directly. Browser/controller audio is routed through Avatar.
Depending on the immutable Pipeline, Avatar returns passthrough audio, routes
through Voice Conversion, or sends normalized 16 kHz mono 20 ms PCM to
Orchestrator for ASR → LLM → TTS.

### `dev-wsl-livekit-mock`

The supervisor extracts pinned LiveKit Server `v1.13.1` from its Docker image
and runs it natively in WSL to avoid Docker Desktop UDP NAT problems. Gateway
creates Rooms and short-lived scoped controller/viewer/Avatar tokens. Avatar is
a Room participant and subscribes only to the current controller identity.

The profiles are mutually exclusive. Stop one before starting the other.

## Important runtime semantics

- `PipelineSpec` is validated once and immutable for a Session.
- Gateway binds one Orchestrator and Avatar through the Scheduler.
- Orchestrator maintains a bounded per-Session event log independently of
  short-lived command requests.
- Gateway bridges formal Orchestrator events to replayable SSE.
- Client event IDs atomically claim side effects for command idempotency.
- Interrupt cancels the active Turn, releases leases, flushes Avatar audio,
  increments generation, publishes acknowledgement, and persists generation
  through Directory CAS.
- Avatar normalizes controller audio before formal ASR ingestion and rejects
  competing audio sources.
- LiveKit viewers cannot publish. A new controller token uses the stable
  controller identity, so joining it replaces the previous controller.

## Development console

Open `http://localhost:5173` after starting a profile. The console currently
provides:

- aggregate service health, latency, detail, manual and five-second refresh;
- dark/light theme with local preference persistence and AA contrast checks;
- Pipeline presets and Session lifecycle;
- aiortc or LiveKit connection and media display;
- browser microphone constraints for live-audio Pipelines;
- text input, explicit wave action, and interrupt;
- Session refresh, Session ID copy, and LiveKit viewer-token creation;
- SSE event display, filtering, clearing, and JSON export;
- Profile, transport, Session status, participant, and generation diagnostics.

The console is deliberately local and is not a production admin surface.

## Verification baseline

The last completed baseline included:

- `make check`: API lint/generation and Ruff passed; 50 tests passed and seven
  profile-gated E2E tests were skipped as designed.
- aiortc running-profile E2E: smoke, two live-audio Pipelines, live
  ASR/LLM/TTS interrupt, and action idempotency passed.
- LiveKit running-profile E2E: controller/viewer/transfer/media/Room cleanup and
  controller microphone → ASR passed.
- Console JavaScript syntax and console contract tests passed.

Run the commands again after migration; this section is historical evidence,
not a substitute for verification in the destination environment.

## Known M1 limitations

- ASR, LLM, TTS, Voice Conversion, and Avatar rendering are deterministic test
  implementations, not production models.
- Authentication is a development bearer-token boundary; internal mTLS and
  production identity are not implemented.
- TURN, recording, egress, SIP/telephony, GPU execution, real weights, and
  external audio ingress remain disabled.
- Aggregate health is request-time dependency probing, not a persistent
  monitoring, alerting, or auto-recovery system.
- Some Gateway idempotency and LiveKit join metadata are process-local and need
  durable recovery design before production.
- Automated SDK media tests exist; perform an explicit Windows-browser/manual
  microphone check when browser UX evidence is required.

## Migration checklist

1. Stop the running profile with `make dev-stop`.
2. Run `make check` and the relevant profile-specific E2E suite.
3. Commit all intended repository files to establish a portable baseline.
4. Move by Git clone or remote fetch so `.git` history is preserved.
5. Do not copy `.venv/`, `.uv-cache/`, `node_modules/`, `.local/`, generated
   secrets, `.xavatar-dev/`, logs, PID files, or Docker/Valkey runtime data.
6. In the destination run `make doctor`, `make bootstrap-dev`, and
   `pnpm --dir web install --frozen-lockfile` when LiveKit browser support is
   needed.
7. Start `make dev-mock`, open the console, and rerun `make check` plus the
   appropriate E2E suite.

## Prompt for a new Codex task

Use this as the first message after opening the migrated repository:

> This is the migrated `xavatar-next` clean-room repository. Read `AGENTS.md`,
> `README.md`, `docs/HANDOFF.md`, `docs/requirements-traceability.md`, relevant
> ADRs, and the relevant architecture documents before changing code. The old
> `xavatar` project is factual reference only and no code may be imported from
> it. Inspect `git status`, run `make doctor` and `make check`, report verified
> state and any environment-specific differences, then continue from the
> current milestone.

## Authoritative references

- Public HTTP: `api/openapi/gateway-v1.yaml`
- Internal RPC: `api/proto/xavatar/v1/`
- Architecture source: `docs/specification/architecture/`
- Accepted decisions: `docs/adr/`
- Requirement evidence: `docs/requirements-traceability.md`
- Commands and developer entry point: `README.md` and `Makefile`

