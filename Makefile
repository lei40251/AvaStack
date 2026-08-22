# AvaStack 顶层 Makefile：开发、测试、验证的入口集合。
# 使用说明见 README.md；标准流程：make doctor -> make bootstrap-dev -> make check
# -> make dev-mock -> make test-e2e -> make dev-stop。
#
# 约定：
# - 所有 Python 命令都经 uv 运行（隔离环境、锁定运行时），见下方
#   UV/UV_CACHE_DIR/PYTHON 变量；
# - api-lint / api-generate 是契约源 -> 生成物的唯一入口（禁止手改 generated/）。

# 使用 bash 作为配方 shell，保证 $(...) 与管道行为可预期。
SHELL := /bin/bash
# uv 缓存目录默认为仓库内 .uv-cache（可用环境变量覆盖）。
UV_CACHE_DIR ?= $(CURDIR)/.uv-cache
UV := UV_CACHE_DIR=$(UV_CACHE_DIR) uv
PYTHON := $(UV) run python
DOCS_HOST ?= 127.0.0.1
DOCS_PORT ?= 8001

# 声明全部目标为 phony（无同名文件），防止与真实文件冲突。
.PHONY: api-lint api-generate bootstrap-dev doctor doctor-media docs-html docs-serve test-unit test-contract test-integration check \
	dev-mock dev-livekit-mock dev-status test-smoke test-direct-audio test-live-audio test-live-conversation test-pipelines test-actions \
	test-livekit-smoke dev-stop test-e2e dev-logs dev-reset

# 契约检查：OpenAPI 结构/路径清单 + protobuf 可编译性（AGENTS.md 验证要求之一）。
api-lint:
	$(PYTHON) tools/api_lint.py

# 契约生成：Python gRPC 桩 + TypeScript 客户端 + manifest（只改源、生成物勿手改）。
api-generate:
	$(PYTHON) tools/api_generate.py

# 开发环境引导：同步全部依赖组并生成契约代码。
bootstrap-dev:
	$(UV) sync --all-groups
	$(MAKE) api-generate

# 开发环境自检（只检查不修改主机设置）。
doctor:
	bash scripts/dev/doctor.sh

# 媒体链路自检（aiortc 测试轨端到端探针）。
doctor-media:
	$(PYTHON) tools/doctor_media.py

# 将 docs/ 下的 Markdown 生成到 site/docs/，供本地浏览或静态托管。
docs-html:
	$(PYTHON) tools/docs_generate.py

# 重新生成并启动本地 HTML 文档静态服务，可通过 DOCS_HOST/DOCS_PORT 覆盖地址。
docs-serve: docs-html
	$(PYTHON) -m http.server $(DOCS_PORT) --bind $(DOCS_HOST) --directory site/docs

# 单元测试：公共库与通用单元测试。
test-unit:
	$(PYTHON) -m pytest libs/python/tests tests/unit

# 契约测试：先 lint + generate 再跑 tests/contract。
test-contract: api-lint api-generate
	$(PYTHON) -m pytest tests/contract

# 集成测试。
test-integration:
	$(PYTHON) -m pytest tests/integration

# 综合检查：契约 + ruff + 全部 pytest（AGENTS.md 的验证基线）。
check: api-lint api-generate
	$(PYTHON) -m ruff check libs/python services scripts tools tests
	$(PYTHON) -m pytest

# 启动默认开发 Profile（aiortc + test 引擎，无 GPU）。
dev-mock:
	$(PYTHON) scripts/dev/supervisor.py start --profile dev-wsl-mock

# 启动 LiveKit 开发 Profile（与 dev-mock 互斥）。
dev-livekit-mock:
	$(PYTHON) scripts/dev/supervisor.py start --profile dev-wsl-livekit-mock

# 查看开发进程状态。
dev-status:
	$(PYTHON) scripts/dev/supervisor.py status

# 冒烟测试：对着已启动的 mock 环境跑基础链路。
test-smoke:
	AVASTACK_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_mock_smoke.py

# 实时音频管线 E2E（AI 语音/变声等组合）。
test-live-audio:
	AVASTACK_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_live_audio_pipelines.py

# 原声直驱（passthrough）专项。
test-direct-audio:
	AVASTACK_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_live_audio_pipelines.py -k passthrough

# 实时对话 E2E。
test-live-conversation:
	AVASTACK_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_live_conversation.py

# 音频管线 + 对话组合。
test-pipelines: test-live-audio test-live-conversation

# 显式动作（AvatarAction）E2E。
test-actions:
	AVASTACK_E2E_BASE_URL=http://127.0.0.1:8080 $(PYTHON) -m pytest tests/e2e/test_actions.py

# LiveKit Profile 下的冒烟测试（需先 dev-livekit-mock）。
test-livekit-smoke:
	AVASTACK_E2E_BASE_URL=http://127.0.0.1:8080 AVASTACK_E2E_MEDIA_BACKEND=livekit \
		$(PYTHON) -m pytest tests/e2e/test_livekit_smoke.py

# 停止开发环境（进程 + Compose）。
dev-stop:
	$(PYTHON) scripts/dev/supervisor.py stop

# 完整 E2E 组合。
test-e2e: test-smoke test-pipelines test-actions

# 查看开发日志。
dev-logs:
	$(PYTHON) scripts/dev/supervisor.py logs

# 破坏性清理（需 CONFIRM_DEV_RESET=1）。
dev-reset:
	$(PYTHON) scripts/dev/supervisor.py reset
