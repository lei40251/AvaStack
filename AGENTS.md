# XAvatar Next agent instructions

These instructions apply to the whole repository. More specific `AGENTS.md`
files may refine them for a subtree but may not weaken the clean-room,
contract, security, or verification rules below.

## Start here

Before changing code, read these files in order:

1. `README.md`
2. `docs/HANDOFF.md`
3. `docs/requirements-traceability.md`
4. Relevant records under `docs/adr/`
5. Relevant source documents under `docs/specification/architecture/`

Inspect `git status` before editing. Existing changes belong to the user; do
not discard or rewrite unrelated work.

## Non-negotiable project boundary

`xavatar-next` is a clean-room implementation. The former `xavatar` project is
only a factual reference. Do not copy or import its application code,
configuration, assets, generated output, package layout, or runtime behavior.
Any fact learned from it must be re-expressed through the contracts and design
documents in this repository. `TEST-ARC-001` enforces this boundary.

## Architecture rules

- FastAPI Gateway is the only public HTTP edge.
- Cross-process calls use contracts in `api/proto/xavatar/v1/`.
- Public HTTP is defined in `api/openapi/gateway-v1.yaml`.
- Edit contract sources, then run `make api-generate`; never hand-edit generated
  Python or TypeScript files.
- Gateway and Orchestrator must not load model weights.
- ASR, LLM, TTS, Voice Conversion, Avatar, Scheduler, Directory, Orchestrator,
  and Gateway remain independently runnable processes.
- A Session has one immutable `PipelineSpec` and stable bound endpoints.
- Orchestrator owns Turn/generation state, model leases, cancellation, and the
  Session event log.
- Avatar owns media transport and enforces one audio source at a time.
- All queues are bounded; all tasks, streams, leases, and sessions need an
  explicit owner and shutdown path.
- Idempotent retries must not duplicate model calls, Avatar actions,
  generations, events, or leases.

## Development profiles

- `dev-wsl-mock`: default aiortc profile.
- `dev-wsl-livekit-mock`: mutually exclusive LiveKit profile.
- Both profiles are local, no-GPU, deterministic M1 environments.
- Public model APIs, real weights, recording, TURN, SIP, and external audio are
  disabled unless a later milestone and ADR explicitly enable them.
- Never commit `.local/`, generated secrets, `.xavatar-dev/`, `.venv/`, caches,
  `node_modules/`, logs, or runtime PID files.

## Standard workflow

```bash
make doctor
make bootstrap-dev
make check
make dev-mock
make test-e2e
make dev-stop
```

For LiveKit changes:

```bash
pnpm --dir web install --frozen-lockfile
make dev-livekit-mock
make test-livekit-smoke
make dev-stop
```

Use `make dev-status` and `make dev-logs` for diagnostics. `make dev-reset` is
destructive and requires the repository's explicit confirmation variable.

## Verification requirements

- Contract-only change: `make test-contract` and `make api-lint`.
- Python change: Ruff plus the closest unit/integration tests.
- Control or media change: the matching running-profile E2E test.
- LiveKit change: `make test-livekit-smoke` under the LiveKit profile.
- Console change: `node --check web/app.js` and
  `pytest tests/contract/test_web_console.py`.
- Theme change: preserve readable dark and light modes and the WCAG AA palette
  regression test.
- Before a milestone handoff: run `make check` and report separately executed
  profile-specific E2E results, because `make check` skips E2E tests when their
  profile environment variables are absent.

Do not claim success from configuration presence alone. Report actual command
results and distinguish automated coverage from manual Windows-browser checks.

## Definition of done

A change is complete only when its contract and ownership are clear, failure
and shutdown paths are handled, relevant docs/traceability are updated, and
the smallest sufficient automated verification passes. New architectural
decisions require an ADR rather than an undocumented implementation choice.

