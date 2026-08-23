# 开发指南

最后更新：2026-08-17

这是 AvaStack 的持续维护入口，面向开发者集中说明当前实现、开发环境、验证基线、
已知限制和后续演进方式。它也适用于迁移仓库或在新的 Codex 任务中继续工作；当细节
发生冲突时，架构源文档与 ADR 仍然是最权威的。

## 使命与边界

`avastack` 是一个新的私有实时数字人平台，依据 `docs/architecture/` 中的
设计语料实现。它刻意不是对前身 `xavatar` 项目的重构或代码迁移。旧项目只能
用于查询事实，绝不能作为代码、配置、资产或运行时模板使用。

## 当前里程碑

- M0 契约冻结与生成式 API 基线：已完成。
- M1 Windows + WSL2 无 GPU mock 平台：已完成，自动化测试通过。
- M2-M4：尚未开始。真实模型选型、硬件、许可、生产身份、容量、保留策略、
  TURN、录制与部署决策需要先有证据支撑的 ADR。

## 已实现的系统

| 组件 | 职责 | 开发端点 |
| --- | --- | --- |
| Web 控制台 | 健康状态、Session/媒体控制、事件与诊断 | `127.0.0.1:5173` |
| FastAPI 网关 | 公共 HTTP、鉴权边界、SSE 与媒体信令 | `127.0.0.1:8080` |
| 编排器 | Turn、生成、事件、ASR/模型流程与取消 | `127.0.0.1:50051` |
| 静态调度器 | Session/Stream/Task 资源租约 | `127.0.0.1:50052` |
| 会话目录 | 基于 Redis 的公开 Session 状态与 CAS | `127.0.0.1:50053` |
| ASR mock | 流式 16 kHz PCM、VAD 与确定性转写 | `127.0.0.1:50101` |
| LLM mock | 确定性流式生成 | `127.0.0.1:50102` |
| TTS mock | 确定性 24 kHz PCM 合成 | `127.0.0.1:50103` |
| 测试数字人 | aiortc/LiveKit 媒体、音频路由与动作 | `127.0.0.1:50104` |
| 语音转换 mock | 连续确定性 PCM 转换 | `127.0.0.1:50105` |
| Valkey | 开发用实时状态 | `127.0.0.1:16379` |
| LiveKit（可选） | LiveKit 配置的房间信令与 RTC | `127.0.0.1:7880` |

每个 Python 服务都是独立进程。八个内部应用服务都暴露标准 gRPC Health 服务；
网关暴露 `/livez`、依赖感知的 `/readyz`、`/metrics`，以及带鉴权的聚合健康检查
`GET /api/v1/dev/health`。

## 配置与媒体流

### `dev-wsl-mock`

数字人直接使用 aiortc。浏览器/控制器的音频经由数字人路由。根据不可变的
Pipeline，数字人会返回直通音频、经由语音转换路由，或将归一化的 16 kHz 单声道
20ms PCM 发送给编排器进行 ASR → LLM → TTS。

### `dev-wsl-livekit-mock`

管理程序从其 Docker 镜像中抽取固定版本的 LiveKit Server `v1.13.1` 并在 WSL 中
原生运行，以避免 Docker Desktop 的 UDP NAT 问题。网关创建房间（Room）以及短期、
作用域受限的 controller/viewer/数字人 token。数字人是房间参与者，且只订阅当前
的 controller 身份。

两个配置互斥。在启动其中一个之前先停止另一个。

## 重要运行时语义

- `PipelineSpec` 只校验一次，且对某个 Session 不可变。
- 网关通过调度器绑定一个编排器与一个数字人。
- 编排器独立于短命的命令请求，维护一个有界的、按 Session 的事件日志。
- 网关将正式的编排器事件桥接为可回放的 SSE。
- 客户端事件 ID 原子地认领副作用，以实现命令幂等。
- 打断取消活动的 Turn、释放租约、刷新数字人音频、递增 generation、发布确认，
  并通过目录 CAS 持久化 generation。
- 数字人在正式 ASR 摄入前归一化 controller 音频，并拒绝竞争的音频源。
- LiveKit viewer 不能发布（publish）。新的 controller token 使用稳定的 controller
  身份，因此加入它会替换前一个 controller。

## 开发控制台

启动配置后在浏览器打开 `http://localhost:5173`。控制台目前提供：

- 聚合服务健康状态、延迟、详情、手动与五秒自动刷新；
- 深色/浅色主题，本地偏好持久化与 AA 对比度检查；
- Pipeline 预设与 Session 生命周期；
- aiortc 或 LiveKit 连接与媒体显示；
- 用于实时音频 Pipeline 的浏览器麦克风约束；
- 文本输入、显式挥手动作与打断；
- Session 刷新、Session ID 复制与 LiveKit viewer-token 创建；
- SSE 事件显示、过滤、清空与 JSON 导出；
- 配置、传输、Session 状态、参与者与 generation 诊断。

控制台刻意保持为本地工具，不是生产管理界面。

## 验证基线

上一次完成的基线包括：

- `make check`：API lint/生成与 Ruff 通过；50 个测试通过，7 个受配置门控的
  E2E 测试按设计被跳过。
- aiortc 运行配置 E2E：smoke、两条实时音频 Pipeline、实时 ASR/LLM/TTS 打断，
  以及动作幂等均通过。
- LiveKit 运行配置 E2E：controller/viewer/transfer/media/房间清理以及 controller
  麦克风 → ASR 均通过。
- 控制台 JavaScript 语法与控制台契约测试通过。

迁移后请再次运行这些命令；本节是历史证据，不能替代目标环境中的验证。

## 已知 M1 限制

- ASR、LLM、TTS、语音转换与数字人渲染是确定性测试实现，不是生产模型。
- 鉴权是开发用 bearer-token 边界；内部 mTLS 与生产身份尚未实现。
- TURN、录制、出口（egress）、SIP/电话、GPU 执行、真实权重与外部音频输入
  仍然禁用。
- 聚合健康检查是请求时的依赖探测，不是持久的监控、告警或自动恢复系统。
- 部分网关幂等与 LiveKit 加入元数据是进程本地的，进入生产前需要持久化的恢复设计。
- 自动化 SDK 媒体测试已存在；当需要浏览器 UX 证据时，请执行一次显式的
  Windows 浏览器/手动麦克风检查。

## 迁移清单

1. 用 `make dev-stop` 停止运行中的配置。
2. 运行 `make check` 以及相关的配置专属 E2E 套件。
3. 提交所有预期的仓库文件以建立可移植基线。
4. 通过 Git clone 或远程 fetch 迁移，以保留 `.git` 历史。
5. 不要复制 `.venv/`、`.uv-cache/`、`node_modules/`、`.local/`、生成的密钥、
   `.avastack-dev/`、日志、PID 文件或 Docker/Valkey 运行时数据。
6. 在目标环境中运行 `make doctor`、`make bootstrap-dev`，并在需要 LiveKit 浏览器
   支持时运行 `pnpm --dir web install --frozen-lockfile`。
7. 启动 `make dev-mock`，打开控制台，重新运行 `make check` 以及合适的 E2E 套件。

## 新 Codex 任务的提示词

在打开迁移后的仓库时，用它作为第一条消息：

> 这是迁移后的 `avastack` 洁净室仓库。在修改代码之前，请阅读 `AGENTS.md`、
> `README.md`、`docs/development-guide.md`、`docs/requirements-traceability.md`、相关 ADR
> 与相关架构文档。旧 `xavatar` 项目仅作事实参考，不得从中导入任何代码。先检查
> `git status`，运行 `make doctor` 与 `make check`，报告已验证状态与任何环境相关
> 差异，然后从当前里程碑继续。

## 权威参考

- 公共 HTTP：`api/openapi/gateway-v1.yaml`
- 内部 RPC：`api/proto/avastack/v1/`
- 架构源文档：`docs/architecture/`
- 已接受的决策：`docs/adr/`
- 需求证据：`docs/requirements-traceability.md`
- 命令与开发者入口：`README.md` 与 `Makefile`
