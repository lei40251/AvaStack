# AvaStack

`avastack` 是私有实时数字人架构的一次洁净室（clean-room）实现，该架构的
设计文档记录在 `docs/architecture/` 目录下。

前身 `xavatar` 仓库仅作为事实参考。本项目不导入它的应用代码、配置、资产或
运行时行为，`TEST-ARC-001` 强制约束这一边界。

## 当前里程碑

- M0：契约冻结与生成式 API 基线 —— 已实现并验证。
- M1：Windows + WSL2 上的无 GPU、协议兼容的 mock 服务 —— 已实现并验证。
- M2-M4：在模型、硬件、许可证、生产身份、容量与数据保留等决策获得有证据支撑
  的 ADR 之前处于阻塞状态。

## 稳定命令

```bash
make doctor
make bootstrap-dev
make api-lint
make api-generate
make test-unit
make test-contract
make test-integration
make doctor-media
make docs-html
make docs-serve
make check
```

## HTML 文档站点

运行 `make docs-html` 会将 `docs/` 下的 Markdown 生成到 `site/docs/`。生成站点采用
API 参考文档式的三栏布局，包含分组导航、全文筛选、页内目录、深浅主题、代码复制、
Mermaid 图表与移动端导航。生成后可直接打开 `site/docs/index.html`；通过静态 HTTP
服务器访问时，搜索与图表体验更稳定。

运行 `make docs-serve` 会先重新生成文档，再在 `http://127.0.0.1:8001` 启动静态
文档服务。可通过 `DOCS_HOST` 和 `DOCS_PORT` 覆盖监听地址，例如：

```bash
make docs-serve DOCS_HOST=0.0.0.0 DOCS_PORT=9000
```

进程管理程序（supervisor）实现了 `dev-mock`、`dev-livekit-mock`、`dev-status`、
`dev-logs`、`dev-stop` 以及需要确认变量的 `dev-reset`。它通过 Docker Compose
启动 Valkey，并将每个应用作为独立的 WSL 进程启动。LiveKit 配置还会运行一个
固定版本的原生 WSL LiveKit 服务器，使 ICE 媒体直接走 WSL 网络，而不是
Docker Desktop 的 UDP NAT。

当前的 M1 实现包含以下独立 gRPC 进程：调度器（Scheduler）、基于 Redis 的
目录（Directory）、编排器（Orchestrator）、确定性的 ASR/LLM/TTS/语音转换
（Voice Conversion）服务、测试数字人 Worker（Test Avatar Worker）以及 FastAPI
网关（Gateway）。回环集成测试验证了正式的 HTTP/gRPC 边界、两条文本流水线
（`BYPASS→TTS` 与 `LLM_CHAT→LLM→TTS`）、PCM 最终送达数字人，以及与确定性
音视频之间的真实本地 aiortc ICE/DTLS/SRTP 交换。Docker/Valkey 生命周期、
实时进程的文本/动作幂等性、原声返回、连续语音转换、带亚 300ms 打断刷新的
实时 ASR→LLM→TTS，以及 LiveKit 的 controller/viewer/transfer/media/cleanup
均已验证。

`UV_CACHE_DIR` 默认指向 `.uv-cache`，因此开发过程无需写入全局缓存。受支持的
运行时为 Python 3.12；只有当所有测试都通过时，才可将更新的 Python 版本用于
仅契约相关的工具。

默认配置为 `config/profiles/dev-wsl-mock.yaml`。它只启动测试提供方，并显式
禁用公共模型 API、真实模型权重、GPU、录制、TURN、SIP 以及可选的外部音频桥接。

开发用 Valkey 发布在 `127.0.0.1:16379`（容器端口 `6379`），以避免与 Windows
侧的软件冲突。执行 `make dev-mock` 后，可运行 `make test-smoke` 进行实时进程的
Session/WebRTC/text/SSE/action/close 检查，运行 `make test-live-audio` 进行
直通/语音转换检查，或在 Windows 浏览器中打开 `http://localhost:5173` 访问本地
控制台。控制台包含依赖感知的服务健康状态（含延迟与自动刷新）、Session/媒体
诊断、Pipeline 控制、文本/动作/打断命令、LiveKit 的 viewer-token 创建、SSE
过滤与事件导出。

对于 LiveKit 配置，先执行一次 `pnpm --dir web install --frozen-lockfile` 安装
锁定的浏览器依赖，然后运行 `make dev-livekit-mock`，再运行 `make test-livekit-smoke`
或使用相同的控制台地址。

## 仓库规则

- 公共 HTTP 只定义在 `api/openapi/gateway-v1.yaml` 中。
- 跨进程 RPC 只定义在 `api/proto/avastack/v1/` 中。
- 生成的文件绝不手工修改。
- 网关与编排器绝不加载模型权重。
- mock 服务保持为独立进程，且不得互相导入。
- 每个队列都是有界的，每个后台任务都有所有者与关闭路径。

需求到测试的基线见 `docs/requirements-traceability.md`。对于仓库迁移或新的
Codex 任务，请从 `AGENTS.md` 与 `docs/development-guide.md` 开始；它们共同保存了实现
规则、已验证状态、已知限制、搭建顺序与续接提示词。
