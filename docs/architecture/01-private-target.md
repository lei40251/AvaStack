# 架构 01：全模型私有化目标架构

> **建议修改（Recommended change）：** ASR、LLM、TTS和数字人全部自托管后，应按不同模型资源池拆分服务；但不要把音频特征、数字人推理和画面合成继续拆成高频跨网络调用。

## 1. 目标拓扑

```mermaid
flowchart LR
    Browser["内网浏览器"]
    LB["内网LB / Ingress"]
    Gateway["Gateway × N"]
    Directory["Session Directory"]
    Scheduler["Resource Scheduler"]
    Orchestrator["Orchestrator × N"]
    ASR["ASR GPU × N"]
    LLM["LLM GPU × N"]
    TTS["TTS GPU × N"]
    VC["Voice Conversion GPU × N，可选"]
    Avatar["Avatar Media Worker × N"]
    LiveKit["LiveKit Server，可选"]
    Offline["离线Avatar Worker（未来，首版无）"]

    Browser -->|"HTTPS控制 / SDP"| LB --> Gateway
    Gateway --> Directory
    Gateway --> Scheduler
    Scheduler -->|"选择Session实例"| Orchestrator
    Scheduler -->|"选择GPU Worker"| Avatar
    Gateway -->|"控制"| Orchestrator
    Gateway -->|"媒体Session控制 / aiortc SDP"| Avatar

    Browser <-->|"aiortc Profile：WebRTC"| Avatar
    Browser <-->|"LiveKit Profile：WebRTC"| LiveKit
    Avatar <-->|"LiveKit SDK Participant"| LiveKit
    Orchestrator <-->|"ASR流"| ASR
    Orchestrator <-->|"LLM Token"| LLM
    Orchestrator <-->|"TTS PCM"| TTS
    Avatar <-->|"变声PCM流"| VC
    Orchestrator <-->|"TTS PCM / AvatarAction / 事件"| Avatar
    Gateway -->|"异步任务"| Offline
```

媒体路径和控制路径必须分开：

```text
控制：浏览器 → Gateway → Orchestrator / Avatar Worker
媒体：浏览器 ↔ Avatar Worker（aiortc）或浏览器 ↔ LiveKit ↔ Avatar Worker
模型流：Orchestrator ↔ ASR / LLM / TTS；Avatar Worker ↔ Voice Conversion
```

Gateway和Scheduler都不搬运持续视频。

## 2. Gateway职责

Gateway是无状态控制入口：

- 用户、应用和设备鉴权。
- 限流、配额和审计。
- 创建、查询和关闭Session。
- 校验并冻结组合式`PipelineSpec`（输入、对话、语音输出、动作策略）；该选择不改变启动时固定的媒体Profile。
- aiortc Profile接收SDP Offer并路由到具体Avatar Worker；LiveKit Profile签发短期Room凭据。
- 调用Scheduler选择Orchestrator和Avatar Worker。
- 将Binding写入Session Directory。
- 协调打断、重连和Session恢复。

Gateway不应该：

- 中转每个RTP包。
- 处理NACK、RTX或Jitter Buffer。
- 转发原始视频帧。
- 加载任何GPU模型。

## 3. Orchestrator职责

Orchestrator负责业务编排，而不是模型推理：

```text
ASR → LLM → TTS → Avatar
```

这条完整链只属于`LIVE_AUDIO + LLM_CHAT + TTS`。原声直驱和变声驱动仍由Orchestrator持有Session生命周期、公开状态和动作控制，但持续PCM不进入Orchestrator；文本播报直接从文本进入TTS，AI文本对话从文本进入LLM，不申请ASR。

具体职责：

- 保存对话历史和当前轮次。
- 处理ASR partial/final事件。
- 向LLM发送上下文并消费流式Token。
- 按标点、长度和最大等待时间切句。
- 调度TTS并消费流式PCM。
- 把输入文本或LLM回复转换为文本语义`AvatarAction`，并编排显式动作API。
- 管理 `utterance_id` 和 `generation_id`。
- 传播取消、超时和降级策略。
- 记录端到端Trace和阶段耗时。

Orchestrator是逻辑协调者，不表示所有大数据都必须经过它。视频始终直连媒体端；规模增大后，TTS PCM也可以由TTS直发Avatar Worker，Orchestrator只分发Binding和接收状态。

## 4. ASR GPU服务

ASR服务只负责：

```text
连续PCM → partial/final识别文本
```

推荐能力：

- 在已建立的ASR流内负责流式VAD和端点检测，并向Orc输出`SPEECH_START`、`SPEECH_END`以及partial/final事件。
- 维护单条音频流上下文。
- 多路Stream动态批处理。
- Session创建时预热或预连接。
- 请求取消和快速释放状态。
- Readiness反映模型已加载和预热完成。

## 5. LLM GPU服务

LLM服务只负责：

```text
对话上下文 → 流式回复Token
```

推荐保留OpenAI-compatible API，便于沿用现有Client并替换推理引擎。生产重点：

- Continuous Batching。
- KV Cache管理。
- 首Token延迟。
- 上下文长度和并发配额。
- 流式取消。
- 模型版本和Prompt版本标识。

对话历史应由Orchestrator拥有，而不是依赖某个LLM实例的内存状态。这样每轮请求可以重新选择实例。

## 6. TTS GPU服务

TTS服务只负责：

```text
文本 + voice_id + 参数 → 流式PCM
```

推荐能力：

- 模型常驻显存。
- 音色Embedding预计算和缓存。
- 首音频包优先。
- 以固定格式连续输出AudioChunk。
- 使用有状态流式重采样器。
- 支持取消旧合成任务。

跨服务仍只传输一条冻结的24 kHz PCM流。Avatar Media Worker在进程内从这条主时间轴派生模型特征和播放数据：

```text
TTS标准24 kHz PCM
  └→ Avatar Media Worker
       ├→ 按所选AvatarEngine要求有状态重采样，生成嘴型/动作特征
       └→ 保留24 kHz主时间轴，编码为播放音频
```

两个内部处理分支必须继承同一时间轴和generation；这不是两条TTS gRPC输出流。

## 7. Avatar Media Worker职责

Avatar Worker负责整个实时数字人媒体闭环，并在启动时只加载一个`AvatarEngine`和一个`MediaAdapter`：

```text
PCM输入
→ Mel / Whisper / HuBERT特征
→ GPU数字人推理
→ 嘴部或面部合成
→ 视频编码
→ WebRTC输出
```

它必须按不可变`PipelineSpec`只接收一条音频驱动源：`PASSTHROUGH`使用MediaAdapter收到的浏览器原声；`VOICE_CONVERSION`由Worker直连变声服务，并用返回的同一份PCM驱动口型和发布音频；`TTS`使用Orchestrator送来的合成PCM。`TEXT`输入不需要订阅上行麦克风轨。驱动源在Session存续期间不可切换或混合。

动作控制与音频来源正交：接口动作和文本语义动作由Orchestrator发送统一`AvatarAction`，音频反应和空闲动作由Worker本地生成，最后按“系统/安全 > 显式API > 文本语义 > 音频反应 > 空闲”分通道确定性仲裁。口型始终从最终实际播放的PCM派生，因此变声路径不会出现原声口型与变声音频错配。

aiortc Profile中它持有`RTCPeerConnection`；LiveKit Profile中它使用LiveKit SDK加入Room。两种Profile都由同一个Worker持有：

- 当前媒体会话或Room Participant。
- Avatar素材和当前帧索引。
- 音频特征上下文。
- 推理和合成队列。
- 音视频PTS时间轴。
- 录制和播放状态。
- 当前Session的 `generation_id`。

音频特征、推理和画面合成应保留在同一个Worker甚至同一个进程。512×512、25 FPS、BGR原始帧约为19.7 MB/s/Session；跨网络传输会额外消耗带宽、序列化和内存复制。

首版不再拆出独立`avatar-service`、`aiortc-media`和`livekit-agent`互相搬运原始帧；它们统一为Avatar Media Worker内部职责。LiveKit Server和Egress仍是独立基础设施。

## 8. 离线Avatar生成Worker（首版不包含）

首版不包含离线Avatar生成链路：实时Worker只消费预生成角色资产。未来引入离线生成时再按以下原则立项：

- 任务耗时长。
- 可以异步排队和重试。
- 不要求实时返回。
- 不应和在线数字人抢GPU。

首选NATS JetStream，企业已有RabbitMQ时可通过ADR整体替换；首版不再把Redis Streams列为候选。无论选择哪一种，都不得使用消息队列搬运每20 ms PCM或每个视频帧。

## 9. GPU资源池

| 资源池 | 负载特征 |
|---|---|
| ASR | 长时间流式、稳定输入、实时率敏感 |
| LLM | KV Cache大、生成时长不确定 |
| TTS | 短时突发、首包敏感 |
| Voice Conversion | 长时间双向流、低延迟、有状态音色转换 |
| Avatar | 持续25 FPS、Deadline敏感 |
| 离线生成（未来项，首版无） | 长任务、可排队 |

推荐优先级：

```text
Avatar / ASR / TTS / Voice Conversion > LLM > 离线Avatar生成
```

不要让离线生成或大上下文LLM请求无约束地抢占实时Avatar所需的GPU资源。

## 10. 目标完整调用链

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant G as Gateway
    participant A as Avatar Worker
    participant O as Orchestrator
    participant S as ASR
    participant L as LLM
    participant T as TTS
    participant V as Voice Conversion

    B->>G: 创建Session（PipelineSpec）
    G->>A: 创建媒体Session（PipelineSpec）
    A-->>G: avatar_session_id + capabilities + READY
    G->>O: StartSession（PipelineSpec + AvatarBinding）
    O-->>G: StartSessionResponse
    G-->>B: session_id + PipelineSpec + media descriptor
    alt aiortc Profile
        B->>G: SDP Offer
        G->>A: 转发Offer
        A-->>G: SDP Answer
        G-->>B: SDP Answer
        B<<-->>A: 建立WebRTC媒体直连
    else LiveKit Profile
        Note over B,G: media descriptor包含Room URL和短期Token
        B<<-->>A: 通过LiveKit Room建立媒体关系
    end
    alt LIVE_AUDIO + BYPASS + PASSTHROUGH（原声直驱）
        B->>A: WebRTC上行音频（Opus）
        A->>A: 解码、重采样、提取音频特征并驱动渲染
        A-->>B: 原声音频 + 数字人WebRTC视频
    else LIVE_AUDIO + BYPASS + VOICE_CONVERSION（变声驱动）
        B->>A: WebRTC上行音频（Opus）
        A->>V: Convert双向PCM流
        V-->>A: 变声PCM + 连续媒体时间戳
        A->>A: 用同一变声PCM生成口型/音频动作
        A-->>B: 变声音频 + 数字人WebRTC视频
    else LIVE_AUDIO + LLM_CHAT + TTS（AI语音对话）
        B->>A: WebRTC上行音频（Opus）
        A->>O: 16 kHz PCM
        O->>S: 双向ASR音频流
        S-->>O: final识别文本
        O->>L: Chat请求
        L-->>O: 流式Token
        O->>T: 短句合成
        T-->>O: 流式PCM
        O->>A: TTS PCM + 时间戳
        A-->>B: TTS音频 + 数字人WebRTC视频
    else TEXT + BYPASS/LLM_CHAT + TTS（文本驱动）
        B->>G: TEXT_INPUT
        G-->>B: 202 Accepted（事件已接收）
        G->>O: 文本 + generation
        opt LLM_CHAT
            O->>L: Chat请求
            L-->>O: 流式Token
        end
        O->>T: 文本或LLM短句合成
        T-->>O: 流式PCM
        O->>A: TTS PCM + 文本语义AvatarAction
        A-->>O: action accepted/completed
        O-->>G: Turn/动作事件
        G-->>B: SSE Turn/动作状态
        A-->>B: TTS音频 + 数字人WebRTC视频
    end
    opt 任意Pipeline上的显式动作控制
        B->>G: AVATAR_ACTION（动作、强度、时长）
        G-->>B: 202 Accepted（事件已接收）
        G->>O: 鉴权、幂等后的动作命令
        O->>A: 规范化AvatarAction
        A-->>O: accepted/rejected/completed
        O-->>G: 动作状态事件
        G-->>B: SSE动作状态
    end
```

图中的`PipelineSpec`在创建Session时已经确定，媒体Profile仍由部署固定。原声直驱不申请任何语音模型；变声驱动只申请Voice Conversion STREAM；文本路径不申请ASR；只有AI语音对话执行完整ASR、LLM和TTS链路。`MotionMode`决定允许手工、音频反应、文本语义或混合动作，但所有动作都经过能力校验和统一仲裁。不能根据音频内容临时猜测Pipeline，也不能在同一媒体流中静默切换驱动源。

下一页：[架构 02：Gateway与对话编排](02-gateway-orchestrator.md)。
