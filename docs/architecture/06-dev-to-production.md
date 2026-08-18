# 架构 06：从开发单实例到生产多实例

## 目标

开发阶段可以不做高可用，但不要采用一套只能在单进程中运行的临时调用方式。最稳妥的原则是：

> 开发和生产保持相同的服务边界、接口、状态机和业务代码；只改变实现注入、模型Runtime镜像、副本数、资源调度、服务发现地址和基础设施等级。

这样开发时只运行每个服务的一个实例，生产时扩展成多个实例，ASR、LLM、TTS、数字人和 Orc 的业务代码基本不需要修改。

## 开发和生产的对应关系

| 能力 | 开发环境 | 生产环境 | 业务代码是否变化 |
| --- | --- | --- | --- |
| Gateway | 1 个实例 | 多实例 + 入口负载均衡 | 不变 |
| Orchestrator | 1 个实例 | 多实例，按会话绑定 | 不变 |
| ASR / LLM / TTS / Voice Conversion | 各1个协议兼容Mock实例 | 各自GPU模型资源池；Voice Conversion按Profile可选 | 适配接口不变，Runtime实现改变 |
| Avatar Worker | Test Avatar实例，支持确定性口型/动作 | 真实引擎多实例，按会话固定 | Worker、能力和`AvatarAction`接口不变，引擎实现改变 |
| Resource Scheduler | 静态配置实现 | 动态容量感知实现 | 调用接口不变 |
| Session Directory | 单节点 Valkey/Redis | Valkey Sentinel、Redis HA或受管高可用 | 数据访问接口不变 |
| 服务发现 | WSL回环端点 + Static Scheduler | Kubernetes DNS + 实例注册 | 配置变化 |
| TLS / 鉴权 | 可简化但接口保留 | 内网证书、mTLS 或服务身份 | 中间件配置变化 |
| 可观测性 | 本地日志和基础指标 | 集中日志、指标、追踪、告警 | 埋点不变 |

## 开发环境推荐结构

已确认的个人开发机是Windows普通笔记本、WSL2、Docker Desktop且无GPU。默认Mock环境中，Valkey和Web工具使用Docker Compose，Gateway、Orc、Scheduler、Directory、模型Mock和aiortc Test Avatar使用WSL独立进程，以保证浏览器到aiortc的本机UDP/ICE路径可验证。另提供可选的`dev-wsl-livekit-mock`：仍使用相同Mock和Test Avatar，只额外启动本机LiveKit Server，用来提前验证Room、Token和Avatar Participant路径；两种媒体Profile不能同时启动。

```mermaid
flowchart LR
    B["Windows浏览器"] --> G["WSL Gateway ×1"]
    G --> O["Orchestrator ×1"]
    G --> R["Redis ×1"]
    G --> S["Static Scheduler ×1"]
    O --> A["ASR ×1"]
    O --> L["LLM ×1"]
    O --> T["TTS ×1"]
    O --> V["Avatar ×1"]
    V <-->|"可选变声PCM"| C["Voice Conversion Mock ×1"]
    V == "默认aiortc：WebRTC" ==> B
    V -. "可选LiveKit Client" .-> LK["本机LiveKit Room"]
    LK -. "WebRTC" .-> B
```

虽然这些应用都运行在同一个WSL发行版中，它们仍是独立进程并通过正式REST/gRPC协议调用。不要在开发模式中让Orc直接`import` ASR、LLM或TTS的Python类，否则生产拆进程时会遇到不同的生命周期、序列化、超时和错误语义。

开发机固定启动协议兼容Mock服务：它们实现同一个protobuf/HTTP接口，返回可重复、可注入延迟/错误的文本、测试音频或测试视频。完整设置见[规格19：Windows无GPU开发环境](19-windows-wsl-dev.md)。

## 保持代码不变的关键抽象

### 统一资源调度接口

Orc 或 Gateway 只依赖逻辑接口：

```python
class ResourceScheduler:
    async def acquire(self, tenant_id, scope, scope_id, requirements): ...
    async def renew(self, lease_id): ...
    async def release(self, lease_id): ...
```

开发环境的 `StaticResourceScheduler` 从配置读取唯一端点；生产环境的 `DynamicResourceScheduler` 查询实例注册、GPU 容量和健康状态。二者返回相同的 `ResourceBindings`。

```text
StaticResourceScheduler  ─┐
                          ├─> ResourceBindings -> Gateway / Orc
DynamicResourceScheduler ─┘
```

业务编排不需要知道当前使用哪个实现。

### 统一 Session Directory

Gateway 通过同一个仓储接口读写会话：

```python
class SessionDirectory:
    async def create(self, session): ...
    async def get(self, session_id): ...
    async def compare_and_set(self, session_id, expected_version, patch): ...
    async def purge(self, session_id, expected_version): ...

这里的Python示意只表达仓储职责；对外gRPC方法名以规格08冻结为准：`CreateSession`、`GetSession`、`CompareAndSetSession`、`PurgeSession`。
```

推荐从集成开发环境开始就使用单节点 Redis。生产只升级 Redis 的部署方式和连接配置，不改变数据模型。进程内实现只适合单元测试，不适合作为常规开发部署，否则 Gateway 重启或切换实例时的行为会与生产不同。

### 统一逻辑服务名

代码中不要硬编码 Pod IP、主机名或端口，统一使用配置：

```yaml
services:
  scheduler: dns:///resource-scheduler:50052
  session_directory: dns:///session-directory:50053
storage:
  realtime_url: redis://valkey:6379/0
  gateway_public_url: https://avastack.internal
```

开发和生产都使用这些逻辑名称；由 Docker Compose DNS、Kubernetes Service 或配置中心将它们解析到实际实例。

## 配置分层示例

公共配置描述接口和业务默认值：

```yaml
# config/base.yaml
protocols:
  internal: grpc
  browser_media: webrtc
timeouts:
  resource_acquire_ms: 1000
  llm_first_token_ms: 5000
audio:
  asr_sample_rate: 16000
  avatar_sample_rate: 24000
```

开发配置只覆盖部署规模和静态端点：

```yaml
# config/dev.yaml
scheduler:
  implementation: static
  bindings:
    asr: 127.0.0.1:50101
    llm: 127.0.0.1:50102
    tts: 127.0.0.1:50103
    avatar: 127.0.0.1:50104
    voice_conversion: 127.0.0.1:50105
storage:
  realtime_url: redis://127.0.0.1:6379/0
```

生产配置启用动态调度和高可用基础设施：

```yaml
# config/prod.yaml
scheduler:
  implementation: dynamic
  endpoint: dns:///resource-scheduler:50052
storage:
  realtime_url: redis://redis-ha.internal:6379/0
security:
  internal_mtls: true
```

配置中不要放明文密码；开发用本地 secret 文件，生产由 Kubernetes Secret、Vault 或企业密钥系统注入。

## 同一服务版本，不同Runtime镜像和副本数

建议每类服务独立构建镜像，并在同一硬件家族的开发、测试、生产环境使用同一个服务版本号：

```text
avastack-gateway:1.4.0
avastack-orchestrator:1.4.0
avastack-asr:1.4.0
avastack-llm:1.4.0
avastack-tts:1.4.0
avastack-voice-conversion:1.4.0
avastack-avatar-worker:1.4.0
```

Mock开发环境把每类服务副本数设为1并使用无GPU测试实现；生产环境根据GPU容量设为N。控制面镜像可以完全复用；模型适配层保持同一版本和契约，但Mock、NVIDIA、国产卡必须按Runtime兼容矩阵分别构建镜像，不能用一个万能镜像掩盖硬件差异。不要维护“开发单体分支”和“生产微服务分支”，否则两套调用行为会迅速分叉。

## 推荐演进阶段

### 阶段一：本地/单机集成

- Windows + WSL2 + Docker Desktop无GPU环境，每个服务一个协议兼容Mock实例。
- Static Scheduler。
- Docker中单节点Valkey。
- 默认使用aiortc WebRTC本机直连；需要验证Room集成时改用`dev-wsl-livekit-mock`并重启，TURN仍仅由单独测试Profile按需启动。
- 所有正式接口、deadline、取消和 `session_id` 都保留。
- 用表驱动场景覆盖原声、变声、文本播报、AI语音/文本对话，以及显式/音频/文本动作仲裁；Mock不能只覆盖一条“标准聊天”路径。

此阶段不需要主从、自动扩缩容、服务网格或跨机房容灾。

### 阶段二：内网测试环境

- 切到 Kubernetes，但仍可保持副本数为 1。
- 使用 Dynamic Scheduler，验证注册、租约和实例端点选择。
- 对ASR/TTS/Voice Conversion/Avatar分别扩成2个副本，验证流Owner、会话粘性和优雅摘流。
- 注入断连、Pod 重启和浏览器弱网，验证超时、取消、重建与指标。

这里先验证多实例语义，再追求高并发。

### 阶段三：生产环境

- Gateway、Scheduler、Orc 多副本。
- 模型服务按 GPU 池和容量动态扩展。
- Redis 高可用，配置和密钥集中管理。
- 完整 readiness、draining、限流、熔断、追踪和告警。
- 按实测容量设置副本数和自动扩缩容阈值。

从阶段一到阶段三，变的是部署清单和配置，不是`PipelineSpec`、模型流、Voice Conversion或`AvatarAction`契约。产品预设可以增加，但必须映射到已验证的组合，不能在生产单独发明路径。

## 现在就应该保留的生产语义

即使开发环境只有一个实例，也不要省略以下机制：

- `session_id`、`request_id`、`trace_id` 和 `generation`。
- deadline、取消传播、幂等创建和资源释放。
- liveness、readiness 和优雅关闭接口。
- 有界队列和背压。
- 资源绑定返回 `instance_id + endpoint + lease_id`。
- 服务地址全部来自配置。
- 模型常驻并在 readiness 前完成预热。
- `PipelineSpec`组合校验、Avatar能力协商、动作幂等/仲裁和变声同源PCM约束。

这些机制在单实例下实现成本不高，却决定了将来能否只靠扩副本进入生产。

## 可以暂缓的高可用能力

开发阶段可以暂时不做：

- Scheduler 多副本选主或强一致状态。
- Redis Sentinel/Cluster。
- Orc 会话无缝迁移。
- Avatar Worker 热备和视频无感切换。
- 自动扩缩容和跨机房容灾。
- 完整服务网格。

但接口应允许以后加入这些能力，尤其不要把会话状态、实例地址和资源占用只藏在某个进程的全局变量中。

## 最终建议

开发阶段采用“微服务边界不变、基础设施最小化”的结构：WSL中每个应用各一个进程（包含Static Scheduler），Docker中运行一个Valkey和Web工具，并始终使用正式gRPC/WebRTC契约。生产阶段替换进程启动方式、模型实现、动态调度、多副本、Valkey高可用和入口负载均衡，业务编排代码不变。

这样既不会在早期承担完整高可用的运维成本，也不会在上线前被迫重写模块间调用代码。

## 相关页面

- 当前项目实际启动和调用路径：[架构 00：当前实现](00-current-system.md)
- 私有化目标结构：[架构 01：私有化目标](01-private-target.md)
- Gateway 和 Orc 的职责：[架构 02：Gateway 与编排](02-gateway-orchestrator.md)
- 资源选择和数字人绑定：[架构 03：调度与绑定](03-scheduling-bindings.md)
- 多副本负载与恢复：[架构 04：多实例负载](04-load-balancing.md)
- 协议、延迟和弱网：[架构 05：协议与可靠性](05-protocols-reliability.md)
