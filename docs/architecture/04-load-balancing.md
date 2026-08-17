# 架构 04：多实例负载均衡

## 核心原则

多实例不等于每一个数据包都可以随机选择实例。这个系统同时存在无状态请求、持续流和有状态媒体会话，负载均衡必须按它们的状态边界设计：

| 服务 | 可以负载均衡的边界 | 是否需要粘性 |
| --- | --- | --- |
| Gateway | 每个 HTTP 请求；WebRTC 会话建立后按会话路由 | 建链阶段需要会话可查询，不要求固定 Gateway |
| Orchestrator | 创建会话时选择一次 | 整个会话固定一个实例 |
| ASR | 新语音流开始时选择 | 一条流固定一个实例 |
| LLM | 每次生成请求开始时选择 | 单次生成固定；会话历史由 Orc 管理 |
| TTS | 每个合成任务开始时选择 | 一句话或一次任务固定 |
| Voice Conversion | 新变声流开始时选择 | 一条双向变声流固定；状态不跨实例迁移 |
| Avatar Worker | 创建数字人会话时选择 | 整个媒体会话强粘性 |
| 离线任务 Worker（未来项） | 每个任务 | 消息队列负责分发和重试 |

因此生产部署不能只在所有服务前放一个四层负载均衡器，然后让它随机分配每一次调用。

## 推荐的调用结构

```mermaid
flowchart LR
    B["浏览器"] --> LB["入口负载均衡"]
    LB --> G1["Gateway 1"]
    LB --> G2["Gateway 2"]

    G1 --> SD["Session Directory"]
    G2 --> SD
    G1 --> RS["Resource Scheduler"]
    G2 --> RS

    RS -. "返回实例端点" .-> O["Orchestrator 池"]
    RS -. "返回实例端点" .-> A["ASR 池"]
    RS -. "返回实例端点" .-> L["LLM 池"]
    RS -. "返回实例端点" .-> T["TTS 池"]
    RS -. "返回实例端点" .-> C["Voice Conversion 池"]
    RS -. "返回实例端点" .-> V["Avatar 池"]

    O --> A
    O --> L
    O --> T
    O --> V
    V <-->|"变声PCM直流"| C
    V == "aiortc Profile：WebRTC" ==> B
    V == "LiveKit Profile：SDK Participant" ==> LK["LiveKit Room"]
    LK == "WebRTC" ==> B
```

Gateway 和 Scheduler 可以部署多个无状态副本。Orc、ASR、TTS、Voice Conversion和Avatar的流在创建时选定实例，后续由实际调用方直接连接该实例。

## 三种服务发现与负载方式

### 方式一：Scheduler 返回实例端点

这是本项目最推荐的方式。实例向调度器注册容量和健康状态，调用方申请资源后直接连接指定端点。

优点是 GPU 容量感知、会话粘性和排障都直观；缺点是需要维护租约、注册和端点生命周期。

### 方式二：Headless Service 加客户端负载均衡

无头 Service 返回所有 Pod 地址，gRPC 客户端在本地按 `round_robin`、最少请求或一致性哈希选择实例。

它适合较无状态的 LLM 单次请求或 TTS 任务，但客户端通常不知道 GPU 显存、模型是否预热等业务容量，因此仍建议结合调度信息。

### 方式三：Envoy、xDS 或服务网格

代理可以统一完成服务发现、熔断、重试、连接池和指标采集。它适合规模较大、运维体系成熟的环境，但不能替代资源调度器对 GPU、模型和数字人会话状态的理解。

第一阶段没有必要为了“微服务化”强制引入完整服务网格。

## gRPC 下普通 Kubernetes Service 的注意点

gRPC 基于长期存在的 HTTP/2 连接。Kubernetes ClusterIP 通常在建立连接时选择后端，而不是为每个 RPC 重新选择。一个 Orc 如果长期只维持一条连接，即使后面有 10 个 ASR Pod，也可能持续把所有新流量发给同一个 Pod。

可选处理方式：

- 由 Scheduler 返回目标 Pod 地址，按会话建立连接。
- 客户端对发现出的多个地址建立多个子连接并执行负载均衡。
- 用支持 gRPC 请求级路由的代理维护后端连接池。

不要依靠频繁断开连接来“碰运气”均衡，这会增加握手、抖动和故障复杂度。

## 各服务的多副本策略

### Gateway

- 入口负载均衡按连接或请求分发。
- 会话权威状态写入共享 Session Directory，不能只放进进程内存。
- 浏览器重连到另一个 Gateway 时，新实例可查询原来的 Orc 和 Avatar 绑定。
- Gateway 不承载模型推理，不需要 GPU。

### Orchestrator

- 创建会话时选择一个 Orc，整个会话固定。
- Orc 保存短期执行状态，共享目录只保存重建和查询所需的最小状态。
- Orc 故障后可终止并重建会话；第一版不必追求无缝迁移正在生成的音频流。

### ASR

- 新的双向流按实例容量分配。
- 一条流中的音频帧、增量文本和最终文本必须属于同一实例。
- 实例故障时，最稳妥的做法是重建 ASR 流；如保存了最近几秒音频，可少量回放以恢复上下文。

### LLM

- 每次生成可选择不同实例，首版由绑定的 Orc 在 Session 内存中持有并传入完整对话消息；LLM 实例不保存权威历史，也不使用尚未定义持久化语义的“上下文句柄”。
- 已开始的 token 流不在实例之间迁移。
- 只对明确未开始处理的请求自动重试；生成到一半后重试可能造成重复答案。

### TTS

- 按一句话或一个 `synthesis_id` 分配实例。
- 音频块携带单调递增的 `sequence`，Orc 可检测重复或缺口。
- 故障时取消当前句并重新合成，不能把两个实例的波形直接拼接后假装连续。

### Voice Conversion

- 由绑定Avatar Worker按`voice_stream_id`申请实例并持有双向流，Orc不转发持续PCM。
- 同一流的音色状态、sequence和媒体时间轴必须留在同一实例；实例故障时明确中止变声流并重建，不能把新实例输出无缝伪装为同一波形。
- Worker必须用变声服务返回的同一份PCM驱动口型并发布下行音频；不支持的profile直接失败，不能负载均衡后静默回退原声。

### Avatar Worker

- 按数字人会话分配，必须固定 Worker。
- Worker 同时持有音频驱动、渲染缓冲、编码器和所选媒体状态：aiortc Profile 持有 WebRTC PeerConnection；LiveKit Profile 持有加入指定 Room 的 LiveKit Participant 客户端、订阅和发布轨道。
- Worker按不可变`PipelineSpec`只使用一条音频源：原声在本地闭环，变声由Worker直连Voice Conversion，TTS音频由Orc送入。文本输入没有上行音轨，但仍绑定同一Worker。接口、文本语义、音频反应和空闲动作全部在这个Worker按channel仲裁，因此所有Pipeline都保持同一Session到Worker的粘性。
- 故障一般意味着重建媒体会话；如果业务要求更强恢复能力，需要在浏览器侧支持 ICE 重启和重新协商。

## 故障、重试与幂等

所有跨服务请求至少携带：

```text
request_id / session_id / trace_id / deadline / attempt
```

推荐的重试边界如下：

| 操作 | 是否自动重试 | 说明 |
| --- | --- | --- |
| 查询会话、健康检查 | 可以 | 无副作用 |
| 获取资源租约 | 可以，但需幂等键 | 防止重复占用 GPU |
| 创建数字人会话 | 仅带幂等键时 | 返回同一创建结果或明确冲突 |
| LLM 已开始生成 | 通常不自动重试 | 可能产生两份答案 |
| TTS 已输出部分音频 | 取消后按整句重做 | 需要新的合成代次 |
| Voice Conversion 已输出部分音频 | 不跨实例透明重试 | 结束旧流并显式重建，保持时间轴可诊断 |
| 重复 AvatarAction | 可以，但需`action_id`幂等 | 返回已有accepted/rejected/completed状态 |
| 释放资源 | 可以 | 应设计成重复释放无副作用 |

重试必须受 deadline 和最大次数约束，并加入抖动退避。实时链路不适合排队几十秒等待恢复。

## 健康检查与优雅摘流

健康状态至少分成：

- `liveness`：进程是否存活，失败后可以重启。
- `readiness`：模型是否已加载、GPU 是否可接新请求。
- `draining`：停止接新会话，但允许旧会话结束。

升级或缩容时按以下顺序操作：

1. 将实例标记为 `draining`。
2. 调度器不再分配新会话。
3. 等待现有会话完成，或到达最大宽限时间。
4. 释放租约并关闭服务。

数字人和流式ASR/Voice Conversion/TTS如果跳过摘流阶段，滚动发布时会大量断开用户会话。

## 下一步

- 资源如何选择和绑定，见[架构 03：调度与绑定](03-scheduling-bindings.md)。
- 各链路应使用什么协议、如何处理弱网，见[架构 05：协议与可靠性](05-protocols-reliability.md)。
- 开发环境只运行一个副本的配置方式，见[架构 06：开发到生产](06-dev-to-production.md)。
