SHELL := /bin/bash
UV_CACHE_DIR ?= $(CURDIR)/.uv-cache
UV := UV_CACHE_DIR=$(UV_CACHE_DIR) uv
PYTHON := $(UV) run python

.PHONY: api-lint api-generate bootstrap-dev doctor doctor-media test-unit test-contract test-integration check \
	dev-mock dev-livekit-mock dev-status test-smoke test-direct-audio test-live-audio test-live-conversation test-pipelines test-actions \
	test-livekit-smoke dev-stop test-e2e dev-logs dev-reset

api-lint:
	$(PYTHON) tools/api_lint.py

api-generate:
	$(PYTHON) tools/api_generate.py

bootstrap-dev:
	$(UV) sync --all-groups
	$(MAKE) api-generate

doctor:
	bash scripts/dev/doctor.sh

doctor-media:
	$(PYTHON) tools/doctor_media.py

test-unit:
	$(PYTHON) -m pytest libs/python/tests tests/unit

test-contract: api-lint api-generate
	$(PYTHON) -m pytest tests/contract

test-integration:
	$(PYTHON) -m pytest tests/integration

check: api-lint api-generate
	$(PYTHON) -m ruff check libs/python services scripts tools tests
	$(PYTHON) -m pytest

dev-mock:
	$(PYTHON) scripts/dev/supervisor.py start --profile dev-wsl-mock

dev-livekit-mock:
	$(PYTHON) scripts/dev/supervisor.py start --profile dev-wsl-livekit-mock

dev-status:
	$(PYTHON) scripts/dev/supervisor.py status

test-smoke:
	XAVATAR_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_mock_smoke.py

test-live-audio:
	XAVATAR_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_live_audio_pipelines.py

test-direct-audio:
	XAVATAR_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_live_audio_pipelines.py -k passthrough

test-live-conversation:
	XAVATAR_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_live_conversation.py

test-pipelines: test-live-audio test-live-conversation

test-actions:
	XAVATAR_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_actions.py

test-livekit-smoke:
	XAVATAR_E2E_BASE_URL=http://127.0.0.1:8080 XAVATAR_E2E_MEDIA_BACKEND=livekit \
		$(PYTHON) -m pytest tests/e2e/test_livekit_smoke.py

dev-stop:
	$(PYTHON) scripts/dev/supervisor.py stop

test-e2e: test-smoke test-pipelines test-actions

dev-logs:
	$(PYTHON) scripts/dev/supervisor.py logs

dev-reset:
	$(PYTHON) scripts/dev/supervisor.py reset
