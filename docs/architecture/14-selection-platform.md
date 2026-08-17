# 选型 14：微服务部署与平台组件

## 本页结论

当前仓库没有 Kubernetes、持久化 Session Directory、服务网格、统一身份、可用的 TURN 部署、OpenTelemetry 后端或外部任务队列。对这些未使用项，本页各给出两个可落地候选，并明确首轮建议。

| 领域 | 首选建议 | 第二候选 | 首期是否引入 |
| --- | --- | --- | --- |
| Kubernetes 打包 | Helm | Kustomize | 已冻结Helm；开发仍用Compose |
| 集群入口 | Envoy Gateway / Gateway API | Traefik / Gateway API | 默认已冻结Envoy Gateway，生产引入 |
| Session/Lease 实时状态 | Valkey + Sentinel | Redis HA/Cluster | 默认已冻结Valkey；M1单实例，M3 HA |
| 持久元数据 | PostgreSQL | 现有企业关系库 | 录制/审计进入生产前引入 |
| 大对象 | S3兼容对象存储 | 现有企业对象存储 | 录制/角色资产进入生产前引入 |
| 内部 mTLS | Istio Ambient | Linkerd | M1 不引入，M3 按安全要求 |
| 用户身份 | 复用企业 OIDC；没有则 Keycloak | authentik | M1 保留认证接口，生产接入 |
| TURN | aiortc Profile用coturn；LiveKit Profile用其TURN能力 | 独立coturn统一承载 | Profile默认已冻结；只启选中实现 |
| 可观测后端 | OTel + Prometheus/Grafana/Loki/Tempo | SigNoz | OTel接口已冻结；M1最小集，M3完整化 |
| 离线任务队列 | NATS JetStream | RabbitMQ Quorum Queue | 仅未来离线任务；首版无离线生成时不部署 |
| GPU 管理 | NVIDIA GPU Operator + 独占整卡 | GPU Operator + Volcano/vGPU 调度 | M2/M3 引入 |

平台组件越多不等于可用性越高。开发阶段保持单副本和相同接口，生产阶段通过配置替换服务发现、状态实现和副本数；业务代码不应感知 Helm、Ingress 或 Redis 拓扑。

## Kubernetes 打包：Helm 与 Kustomize

### Helm

Helm 适合把整个私有化产品作为带版本的安装包交付给不同客户或不同环境，支持 values、依赖、升级和回滚。[Helm 官方介绍](https://helm.sh/docs/intro/introduction/)

### Kustomize

Kustomize 用 base + overlay 修改原生 YAML，已经集成进 `kubectl`，更透明，适合固定内部集群和 GitOps 管理。[Kubernetes Kustomize 文档](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/kustomization/)

本轮冻结Helm，因为项目目标包含离线、私有化、多环境交付。Chart中保留`mock`、`single-node`、`production` values。新项目不再同时生成Kustomize overlay，避免两套部署源互相漂移；若企业平台强制Kustomize，必须在M0用ADR整体替换Helm，而不是并存。

## 集群入口：Gateway API，而不是新增旧式 Ingress 依赖

Kubernetes 官方已把 Ingress API 标为冻结，并建议新能力转向 Gateway API。[Kubernetes Ingress 文档](https://kubernetes.io/docs/concepts/services-networking/ingress-controllers/)

### 集群入口候选对比

| 候选 | 适合点 | 代价 | 建议 |
| --- | --- | --- | --- |
| Envoy Gateway | Gateway API、HTTP/gRPC 路由、后续流量策略能力强 | 组件和策略学习成本较高 | gRPC 控制面首选 |
| Traefik | 安装和日常运维较直接，也支持 Gateway API/GRPCRoute | 复杂流量治理能力需要按版本验证 | 小团队/简单集群候选 |

Envoy Gateway 有官方 gRPC Route 文档，适合本项目内部大量 gRPC 接口。[Envoy Gateway gRPC 路由](https://gateway.envoyproxy.io/docs/tasks/traffic/grpc-routing/)

这里的 Kubernetes Gateway 与业务 `gateway` 服务不是同一个东西：前者做 L4/L7 流量入口，后者做鉴权、Session API 和信令。WebRTC 的 RTP/RTCP UDP 不应硬塞进普通 HTTP Gateway；Avatar/TURN 媒体端口使用专用 LoadBalancer、NodePort 或内网四层负载入口。

## 状态存储：Valkey/Redis 与 Sentinel/Cluster

当前 Session、任务和绑定主要在进程内字典中，多副本后不可共享，也不能在进程重启后恢复。实时音视频不进状态库；Valkey/Redis只存Session、Lease、Binding、幂等键和少量控制状态。

### 状态存储候选对比

| 候选 | 优势 | 风险/代价 | 建议 |
| --- | --- | --- | --- |
| Valkey + Sentinel | Redis 协议生态；许可证和社区治理适合私有化；非分片 HA 简单 | 异步复制仍存在故障写入窗口；客户端要支持 Sentinel | 首选 |
| Redis HA/Cluster | 客户端和商业支持生态成熟；Cluster 可分片 | 版本/许可证/商业条款需采购和法务确认；Cluster 运维更复杂 | 已有 Redis 标准时采用 |

Valkey Sentinel 能监控主从并自动故障转移，官方建议健壮部署至少三个 Sentinel；它并不保证故障时所有已确认写入都绝对保留。[Valkey Sentinel 官方文档](https://valkey.io/topics/sentinel/)

首期开发使用单实例；生产基线是 1 主 + 2 从 + 3 Sentinel 或等价 Operator。当前状态规模不需要一开始就上 Cluster。只有单实例容量或 key 数量成为证据化瓶颈时，才引入分片。

Valkey/Redis不是录制、审计和业务配置的唯一持久库。生产启用录制时使用PostgreSQL或现有企业关系库保存租户、角色、录制索引和审计元数据，使用S3兼容对象存储保存录制与角色大对象。关系库和对象存储不进入20 ms媒体热路径，但必须有迁移、加密、备份、留存删除和RPO/RTO演练。

## 内部 mTLS：先保留接口，再决定 Mesh

### Istio Ambient

Ambient 模式使用节点级 ztunnel 提供身份和 mTLS，可按需再增加 L7 waypoint，避免每个 Pod 都必须有 sidecar。[Istio Ambient 概览](https://istio.io/latest/docs/ambient/overview/)

### Linkerd

Linkerd 强调自动 mTLS、服务身份和较轻的运行模型，对纯服务间通信更直接。[Linkerd 自动 mTLS](https://linkerd.io/2/features/automatic-mtls/)

建议 M1/M2 不引入 Mesh：开发网络使用明确定义的 gRPC client/server TLS 接口和测试身份，先验证业务闭环。M3 如果组织已经有 Istio，选 Ambient；如果没有且需求仅是轻量 mTLS/指标，可评估 Linkerd。

无论选哪一个，都禁止平台自动重试非幂等的 LLM/TTS/媒体流。流式调用的 deadline、取消、幂等和重新生成必须由 Orc 明确控制。

## 用户身份：优先接现有企业 OIDC

当前 aiohttp 路由没有完整用户认证，且 CORS 配置过宽。生产不应自制用户名密码系统。

优先级是：

1. 如果内网已有 AD/LDAP 对应的 OIDC/SAML 身份平台，直接复用。
2. 如果没有统一身份，首选 Keycloak；它适合企业 OIDC/OAuth2、SAML、LDAP/AD 联邦。
3. 第二候选是 authentik，部署和管理体验较直接，同样支持 OIDC/OAuth2、LDAP、SAML 等 Provider。[authentik Provider 文档](https://docs.goauthentik.io/providers/)

浏览器使用 Authorization Code + PKCE；Gateway 校验 JWT 并把 `tenant_id/user_id/roles` 写入内部可信上下文。服务身份使用工作负载证书或 client credentials，不复用用户 token，也不把身份逻辑散落到模型 Worker。

最终 Keycloak 与 authentik 的选择取决于公司是否已有 LDAP/AD、MFA、审计和运维经验；如果已有企业 IdP，两者都不应新增。

## TURN：按媒体实现选择

当前代码只有一个 `turn:127.0.0.1:9001` 和共享静态凭据，不能证明 TURN 已运行，也不适合多用户生产。

| 候选 | 适用边界 | 建议 |
| --- | --- | --- |
| coturn | aiortc开发Profile | 随aiortc启用 |
| LiveKit TURN | LiveKit多人和录制Profile | 随LiveKit启用；可选电话桥复用同一Room路径 |

coturn 支持 UDP/TCP/TLS、短期凭据和 REST 认证模式，适合完全自托管。[coturn 官方仓库](https://github.com/coturn/coturn)

Gateway 应按本次Session选择的MediaTransport返回对应短时凭据，浏览器只拿到当前会话需要的地址和过期时间。即使都是内网，跨 VLAN、防火墙或仅允许 TCP/TLS 的网络仍可能需要 TURN；是否强制中继由弱网测试决定。

## 可观测性：固定 OpenTelemetry，后端可替换

接口层先固定 OpenTelemetry，而不是让业务代码直接依赖某个监控产品。OTel Collector 可以统一接收、处理和导出 traces、metrics、logs，并提供批处理、重试和过滤能力。[OpenTelemetry Collector 文档](https://opentelemetry.io/docs/collector/)

### 候选 A：Grafana 开源栈

- Prometheus：指标。
- Loki：日志。
- Tempo：Trace。
- Grafana：统一查询和看板。

Tempo 与 Prometheus、Loki、Grafana 组合成熟，适合希望每个组件可独立扩展的运维团队。[Grafana Tempo 文档](https://grafana.com/docs/tempo/latest/)

### 候选 B：SigNoz

SigNoz 是以 OpenTelemetry 为基础的自托管一体化可观测平台，把日志、指标、Trace 和告警放在同一产品中。[SigNoz 官方介绍](https://signoz.io/docs/what-is-signoz/)

首选 Grafana 栈，如果公司已经有 Prometheus/Grafana 运维体系；如果团队小、希望减少多个 UI 和查询系统，则优先 PoC SigNoz。两者都通过 OTel Collector 接入，因此更换后端不应修改业务埋点。

## 离线任务队列：不能放实时媒体

当前 `TaskManager` 使用进程内 `ThreadPoolExecutor` 和字典保存角色生成任务。进程退出会丢失状态，多副本也无法领取同一个任务队列。

| 候选 | 优势 | 适用情况 | 建议 |
| --- | --- | --- | --- |
| NATS JetStream | 持久化、重放、消费者和工作队列语义；同时可承载轻量事件 | 角色预处理、异步通知、审计事件 | 首选 |
| RabbitMQ Quorum Queue | 成熟路由、确认、死信和基于 Raft 的复制队列 | 团队已有 RabbitMQ 或任务路由复杂 | 第二候选 |

官方能力见 [NATS JetStream](https://docs.nats.io/nats-concepts/jetstream) 和 [RabbitMQ Quorum Queues](https://www.rabbitmq.com/docs/next/quorum-queues)。

ASR PCM、LLM token、TTS PCM 和实时视频帧不得经过消息队列；它们使用有 deadline 和 backpressure 的 gRPC Streaming/WebRTC。队列只用于离线、可重试、可恢复的工作。

## GPU 管理与调度

当前项目固定使用第 0 张 GPU，一个进程加载模型并用 `max_session` 限制会话，没有跨节点资源发现、显存感知或动态调度。预期硬件可能是RTX 4090或国产加速卡，因此平台不能只提供一个CUDA镜像。

### 候选 A：GPU Operator + 独占整卡

NVIDIA GPU Operator 自动管理驱动、Container Toolkit、Device Plugin、GPU 标签和 DCGM 监控，是受支持的NVIDIA数据中心GPU节点标准基线。[NVIDIA GPU Operator 官方说明](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/index.html)

RTX 4090没有MIG，首期只能整卡分配或经过验证的时间共享；而且GPU Operator官方支持矩阵主要针对NVIDIA数据中心生产驱动，4090集群必须单独验证驱动、Device Plugin和监控组合，不能把“能运行”写成厂商正式支持。[GPU Operator平台支持](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/platform-support.html)

Scheduler 根据模型、角色缓存、`active_streams`、显存余量和排队长度分配业务会话。Kubernetes 只做粗粒度资源放置，业务 Scheduler 做 Session/模型容量选择。

国产卡必须单独实现`AcceleratorRuntime`适配与镜像变体，并以厂商提供的PyTorch、容器运行时和算子兼容矩阵为准。即使某厂商宣称“CUDA兼容”，也必须逐项验证vLLM/SGLang、FunASR、CosyVoice、Ditto、视频编码和监控；不得直接复用NVIDIA镜像或`nvidia.com/gpu`资源名。

### 候选 B：GPU Operator + Volcano/vGPU 共享

当 GPU 数量少、离线任务多或需要队列、公平共享、拓扑感知时，再评估 Volcano；它提供 GPU sharing、vGPU 和拓扑调度能力。[Volcano 用户指南](https://volcano.sh/docs/userguide/user_guide/)

共享 GPU 会引入相互干扰、显存超卖和尾延迟抖动。实时 Avatar、ASR、TTS 首期不建议按时间片混部；先以独占/MIG 获取可重复的容量数据。LLM 推理引擎内部的 batching 与 Kubernetes GPU sharing 也不是一回事，不能重复超卖。

## 开发到生产如何尽量不改代码

```text
开发：Compose + 单实例 Valkey + Static Scheduler + 无 mTLS + Mock/本地 Worker
预生产：Kubernetes + Helm + 单副本 Worker + OTel + coturn + 企业 OIDC
生产：增加副本、Sentinel、Dynamic Scheduler、Gateway API、可选 Mesh
```

保持不变的是 protobuf/OpenAPI、Session/Lease 状态机、配置 Schema、Worker 健康接口和测试套件。允许变化的是 DNS、Secret、证书、实例数、资源限制和基础设施实现。

首轮具体决策与验证顺序见[决策表 15](15-decision-register.md)。
