# 架构 05：协议、性能与可靠性

## 推荐协议矩阵

不是所有模块都需要同一种协议。控制面看重清晰和幂等，实时数据面看重持续传输、取消和背压，浏览器媒体链路还需要拥塞控制与抗丢包。

| 调用关系 | 推荐协议 | 传输内容 | 选择原因 |
| --- | --- | --- | --- |
| 浏览器 ↔ Gateway | HTTPS REST + SSE | 登录、建会话、文本输入、显式动作；下行字幕、状态、动作结果、错误和打断确认 | 两种媒体后端、所有Pipeline共享同一业务事件契约 |
| 浏览器 ↔ 启动时选定的MediaAdapter | WebRTC | 麦克风音频、数字人音视频和WebRTC传输状态 | aiortc直连或LiveKit房间；同一部署只启一个 |
| 现有SIP Server → Gateway（可选扩展） | gRPC Unary + mTLS | 已认证AOR、Call-ID和业务授权 | 仅电话原媒体需要进入AI时启用 |
| 现有SIP媒体层 ↔ External Audio Bridge（可选扩展） | 双向gRPC PCM Streaming或RTP | 电话双向音频和呼叫事件 | Bridge把电话变成普通Room Participant |
| Gateway → Scheduler | gRPC Unary | 资源申请、续租、释放 | 强类型、小请求、明确 deadline |
| Gateway → Orc | gRPC Unary/Streaming | 创建会话、控制事件、状态回传 | 兼顾控制和持续事件 |
| Orc ↔ ASR | 双向 gRPC Streaming | 上行 PCM 帧、下行增量/最终文本 | 两个方向可独立持续发送 |
| Orc ↔ LLM Service | gRPC Server Streaming | 请求上下文、下行token | 项目内部协议固定；HTTP/SSE只存在于LLM Service到localhost Runtime的适配层 |
| Orc ↔ TTS | gRPC Server Streaming | 文本和音色配置、下行 PCM 块 | 首包可播放，支持取消和背压 |
| Avatar Worker ↔ Voice Conversion | 双向 gRPC Streaming | 上行原声PCM、下行变声PCM和流状态 | Worker直接持流，避免Orc中转并保持音频/口型同源 |
| Orc ↔ Avatar Worker | gRPC Streaming | TTS PCM、`AvatarAction`、控制、动作状态和时间戳 | 避免落盘，保持顺序、能力校验和会话关联 |
| 离线任务 → Worker | 消息队列 | 批量生成、导入、长耗时渲染 | 可排队、重试和削峰 |

所有服务都在私有内网时，模型服务之间一般不需要把媒体再封装成 WebRTC。内部实时模型流优先使用 gRPC，外部参与者与媒体平面使用 WebRTC。首版不使用LiveKit SIP；只有电话原媒体必须进入AI时，才启用规格17定义的非SIP External Audio Bridge。

## 双向 gRPC Streaming 是什么

普通 HTTP 调用通常是一问一答；双向 gRPC Streaming 会在一条 HTTP/2 连接上建立一个长期 RPC，客户端和服务端都可以独立、连续发送消息。

以 ASR 为例：

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant A as ASR Worker

    O->>A: Start(language, sample_rate)
    O->>A: AudioChunk(sequence=1)
    O->>A: AudioChunk(sequence=2)
    A-->>O: PartialText("你")
    O->>A: AudioChunk(sequence=3)
    A-->>O: PartialText("你好")
    O->>A: EndOfUtterance
    A-->>O: FinalText("你好")
```

两个方向不需要严格交替。Orc 可以继续发送音频，同时 ASR 返回增量文本；任一方都可以取消流。gRPC 还提供强类型消息、HTTP/2 多路复用、deadline、流控和状态码，适合内网微服务实时传输。

它不是 UDP，也不直接负责网络丢包恢复；底层 TCP 会保证有序可靠交付。网络抖动严重时，TCP 重传会表现为延迟上升，所以仍需要 deadline、有限缓冲和背压。

## 统一数据契约

每个流式消息应携带可诊断和可去重的信息：

```text
session_id
stream_id / request_id
sequence
timestamp_ms
trace_id
generation
payload
```

音频契约还应固定：

```text
codec = PCM_S16LE
sample_rate = 16000 或 24000
channels = 1
frame_duration_ms = 20
```

不要让每个服务自行猜测采样率、声道或字节序。浏览器WebRTC音频由Avatar Media Worker解码，并使用有状态重采样器规范化为ASR和Voice Conversion输入要求的16 kHz PCM；TTS与Voice Conversion跨服务输出固定24 kHz PCM，Avatar Worker从最终实际播放的同一份PCM派生口型和音频动作特征。重采样状态不得跨Session复用。

文本事件建议区分：

- `ASR_PARTIAL`：可能被后续结果替换，不触发最终业务动作。
- `ASR_FINAL`：一句话确认完成，可以提交给 LLM。
- `LLM_DELTA`：增量 token，用于分句和字幕。
- `LLM_DONE`：本轮生成结束。
- `INTERRUPT`：用户打断，携带新的 `generation`，旧代次后续数据全部丢弃。
- `TEXT_INPUT`：`input_mode=TEXT`的正式输入，按`conversation_mode`直达TTS或先进入LLM。
- `AVATAR_ACTION`：按动作channel、媒体时间戳、强度、时长和中断策略控制数字人；使用`action_id`幂等。
- `ACTION_ACCEPTED/REJECTED/COMPLETED`：Avatar Worker能力校验和动作仲裁的确定结果。

动作消息不携带原始音频或引擎私有对象。外部客户端不能提交系统来源和最终优先级；所有API、文本语义、音频反应和空闲动作都在Worker规范化并按固定优先级仲裁。音频反应动作使用媒体sample时间戳，不能使用跨机器wall clock猜测与口型的同步点。

## 延迟主要耗在哪里

Orc 多一次内网调用通常不是主要延迟来源。真正的热点一般是：

1. ASR 等待切句和首个稳定文本。
2. LLM 首 token 时间。
3. TTS 等待完整长句后才开始合成。
4. 数字人推理、视频编码和队列积压。
5. 浏览器弱网下的重传、抖动和拥塞降码率。
6. 变声流的有状态推理、重采样和首个变声音频包。

优先优化项：

| 优先级 | 优化 | 目标 |
| --- | --- | --- |
| P0 | ASR 流式增量 + VAD 快速切句 | 尽早确定用户一句话 |
| P0 | LLM token 流式返回 | 降低首响应时间 |
| P0 | 按标点/长度增量分句并流式 TTS | 不等整段答案 |
| P0 | TTS PCM 直接流到数字人 | 避免临时文件和完整音频等待 |
| P0 | 全链路打断和代次号 | 用户说话后立即停止旧回答 |
| P0 | 变声输出PCM同时驱动口型与音频发布 | 避免变声前后错位 |
| P0 | 动作按媒体时间戳和channel有界仲裁 | 接口、文本和音频动作可预测共存 |
| P1 | 模型常驻、预热和连接复用 | 消除冷启动与重复握手 |
| P1 | 有界队列、背压和丢弃过期视频帧 | 避免延迟越积越大 |
| P1 | 记录 ASR final、LLM 首 token、TTS 首音频、首视频时间 | 用数据定位瓶颈 |

只要 Orc 不转码、不落盘、不复制整段大对象，并且用持续连接直接转发小块数据，它带来的延迟通常远小于模型首包时间。它带来的好处是统一打断、超时、追踪和资源释放。

## 外部弱网由谁负责

外部抗弱网主要发生在参与者与启动时选定的MediaAdapter之间。aiortc Profile是浏览器直连；LiveKit Profile是浏览器到LiveKit。电话RTP只在可选外部音频桥启用时存在：

```text
浏览器 WebRTC <---- 弱网 ----> aiortc PeerConnection
浏览器 WebRTC <---- 弱网 ----> LiveKit Room
电话 <---- SIP侧RTP/WebRTC弱网 ----> 现有SIP系统
现有SIP媒体层 <---- 内网PCM或RTP ----> External Audio Bridge（可选）
```

WebRTC 的 DTLS-SRTP、RTP/RTCP、拥塞控制、抖动缓冲和反馈机制共同工作：

- NACK/RTX 请求重传仍有播放价值的丢失包。
- PLI/FIR 请求编码器尽快产生关键帧，帮助视频恢复。
- 接收端 jitter buffer 平滑轻微乱序和抖动。
- RTCP 反馈和拥塞控制根据带宽变化调整发送速率。
- ICE、STUN/TURN 负责建立可达路径；路径失效时可以 ICE restart。
- 音频可考虑 Opus FEC；视频是否启用冗余需结合带宽和实现能力测试。

相关标准与观测字段可参考 [WebRTC 传输规范 RFC 8834](https://www.rfc-editor.org/rfc/rfc8834.html)、[WebRTC 丢包与 FEC RFC 8854](https://www.rfc-editor.org/rfc/rfc8854.html)和 [W3C WebRTC Statistics](https://www.w3.org/TR/webrtc-stats/)。

私有化部署也建议准备内网 TURN。aiortc Profile使用coturn，LiveKit Profile使用其配置的TURN能力；二者不会同时启动。即使没有公网 NAT，严格防火墙、跨 VLAN 或 UDP 受限仍可能导致端到端 UDP 不通。TURN 是兜底路径，不应默认让所有媒体都中继。

## 当前实现中需要优先关注的媒体问题

当前 H.264 码率被限制在 2–4 Mbps：

{{source:../../../server/rtc_manager.py::_set_target_bitrate}}

当可用带宽低于 2 Mbps 时，这个硬下限会限制拥塞控制的降级空间。生产前应改为按分辨率、帧率、网络反馈和业务最低画质设置更合理的上下限，而不是全局硬编码。

WebRTC 音视频轨道队列目前容量为 100，详细实现和风险见[aiortc / PyAV 媒体路径](../knowledge/aiortc-pyav-media.md)。25 FPS 下，100 个视频帧理论上可以累积约 4 秒旧画面。实时数字人应优先保持“新鲜”：

- 音频维持连续性，设置较小的有界 jitter/发送缓冲。
- 视频积压时丢弃过期非关键帧，等待最新帧或关键帧。
- 不以无限扩容队列解决消费者变慢问题。
- 监控队列深度、帧年龄，而不只监控队列长度。

## 内网微服务异常处理

内部使用 gRPC 仍要显式配置：

- **Deadline**：每个调用有最大可接受时间，不能无限等待。参见 [gRPC Deadlines](https://grpc.io/docs/guides/deadlines/)。
- **Keepalive**：及时发现半开连接，但间隔不能短到造成网络和服务压力。参见 [gRPC Keepalive](https://grpc.io/docs/guides/keepalive/)。
- **Flow control**：消费者慢时让生产者减速，避免内存无限增长。参见 [gRPC Flow Control](https://grpc.io/docs/guides/flow-control/)。
- **Health checking**：调度前确认实例可接流，而不只是端口可连接。参见 [gRPC Health Checking](https://grpc.io/docs/guides/health-checking/)。
- **取消传播**：浏览器断开或用户打断时，从Gateway、Orc一路取消到LLM、TTS和Avatar；变声流由Avatar Worker直接取消并释放其STREAM租约。
- **限量重试**：只重试幂等或尚未开始输出的操作。

网络恢复不等于业务恢复。连接断开后还要根据 `session_id`、`generation` 和租约状态决定续接、重建还是终止。

## 建议监控指标

每个会话至少记录：

- ASR 首个 partial、final 延迟和实时率。
- LLM 排队、首 token、token/s 和取消时间。
- TTS 首音频、实时率、音频块积压。
- Voice Conversion首包、实时率、缓冲深度、取消时间和profile错误。
- Avatar 推理耗时、编码耗时、发送队列帧龄。
- AvatarAction按来源/channel的accepted、rejected、替换、排队、融合和完成延迟。
- WebRTC RTT、jitter、packetsLost、NACK/PLI、可用出站码率和实际码率。
- 端到端从用户停顿到第一段可听声音、第一帧口型的延迟。

只有把同一个 `trace_id` 贯穿所有服务，才能判断问题来自模型、编排、队列还是浏览器网络。

## 下一步

- 多实例如何分配和重试，见[架构 04：多实例负载](04-load-balancing.md)。
- 如何在开发和生产中复用同一套协议与代码，见[架构 06：开发到生产](06-dev-to-production.md)。
- 单一媒体后端和可选电话媒体桥的配置边界，见[规格 16：媒体与电话 Profile](16-media-telephony-profiles.md)。
