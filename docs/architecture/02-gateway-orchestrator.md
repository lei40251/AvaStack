# 架构 02：Gateway与对话编排

本页回答两个核心问题：Gateway具体怎么实现，以及为什么ASR、LLM、TTS、数字人不直接相互调用。

## 1. Gateway对外接口

推荐提供：

```text
POST   /api/v1/sessions
POST   /api/v1/sessions/{id}/webrtc/offer
POST   /api/v1/sessions/{id}/events
GET    /api/v1/sessions/{id}/events     # SSE状态与字幕
GET    /api/v1/sessions/{id}
DELETE /api/v1/sessions/{id}
```

这些接口分别负责创建Session、SDP协商、提交控制事件、接收SSE状态/字幕/动作结果、查询和关闭。创建请求必须显式提交不可变`PipelineSpec`，分别选择输入、对话、语音输出和动作策略；这是业务能力组合，不是客户端选择媒体后端。`TEXT_INPUT`是文本驱动的正式入口，`AVATAR_ACTION`是任意Pipeline都可叠加的显式动作入口，二者都必须进入当前Session的Orchestrator，不能绕过generation、能力校验、幂等和审计。`INTERRUPT`只适用于存在Turn或排队TTS输出的组合。只有电话原媒体扩展进入发布范围时，才额外生成`/api/v1/call-authorizations`。

## 2. 创建Session的调用顺序

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant G as 任意Gateway
    participant S as Resource Scheduler
    participant R as Session Directory
    participant O as Orchestrator-2
    participant A as AvatarWorker-5
    participant L as LiveKit（仅对应Profile）

    B->>G: POST /api/v1/sessions（PipelineSpec）
    G->>G: 鉴权、幂等、配额和组合校验
    G->>S: AcquireResources(SESSION, session_id, requirements)
    S-->>G: SESSION lease(owner=orchestrator-2) + 两个Binding
    G->>R: CreateSession保存Binding、Owner和TTL（ALLOCATED）
    R-->>G: SessionRecord（ALLOCATED + version）
    alt LiveKit Profile
        G->>L: CreateRoom
        L-->>G: Room descriptor
        G->>G: 分别签发浏览器Token和Avatar Token
        G->>A: CreateAvatarSession(PipelineSpec) + livekit_join + OrchestratorBinding
        A->>L: 以内置LiveKit Client加入Room
        L-->>A: Participant加入确认
        A-->>G: avatar_session_id + capabilities + READY
    else aiortc Profile
        G->>A: CreateAvatarSession(PipelineSpec) + OrchestratorBinding
        A-->>G: avatar_session_id + capabilities + READY
    end
    G->>O: StartSession(PipelineSpec) + SESSION lease + AvatarBinding
    O-->>G: StartSession确认并开始续租
    G->>R: CAS状态为CONNECTING
    R-->>G: SessionRecord（CONNECTING + 新version）
    G-->>B: session_id + PipelineSpec + capabilities + media descriptor

    alt aiortc Profile
        B->>G: POST /api/v1/sessions/{id}/webrtc/offer
        G->>R: 查询AvatarBinding
        R-->>G: AvatarBinding
        G->>A: 转发SDP Offer
        A-->>G: SDP Answer
        G-->>B: SDP Answer
        B<<-->>A: WebRTC媒体直连
    else LiveKit Profile
        B->>L: 使用浏览器Participant Token加入Room
        L-->>B: Participant加入确认
        B<<-->>L: WebRTC媒体
        A<<-->>L: 订阅controller并发布数字人音视频
    end
```

aiortc Profile中Gateway只转发一次SDP，后面的RTP/RTCP不经过Gateway。LiveKit Profile中Gateway也不转发媒体：它调用Server API、签发最小权限Token并把独立的Avatar Token交给绑定Worker；浏览器和Avatar Worker分别作为Participant连接LiveKit Room。

## 3. 为什么不让模型直接级联

表面上最短的调用是：

```text
ASR → LLM → TTS → Avatar
```

但这样会让ASR承担它不应该知道的业务信息：

- 当前是复述还是聊天。
- 对话历史在哪里。
- 使用哪个LLM模型或知识库。
- 当前Session选择什么音色。
- LLM失败后是否降级为复述。
- 哪个Avatar Worker持有当前WebRTC连接。
- 用户打断时应取消哪些任务。

继续级联后，LLM需要知道TTS，TTS又需要知道Avatar，最终每个服务都和下游协议、部署和故障策略耦合。

在需要模型对话时，Orchestrator将职责收敛为：

```text
ASR：音频 → 文字
LLM：上下文 → 回复文字
TTS：文字 → 音频
Avatar：音频 → 数字人音视频
Orchestrator：调用顺序、状态、取消、路由和错误处理
```

各组合只调用需要的阶段：原声直驱不调用语音模型；变声驱动由Avatar Worker直连Voice Conversion Service；文本播报只调用TTS；AI文本对话调用LLM和TTS；AI语音对话才调用ASR、LLM和TTS。Orchestrator仍是Session租约Owner，负责生命周期、公开状态、文本语义动作和接口动作，但不接收原声/变声直驱的持续PCM。所有动作最终规范化为`AvatarAction`并交给Worker仲裁。

## 4. 编排层会不会增加延迟

会增加少量成本：

- Protobuf序列化。
- 内网转发。
- 内存复制。
- Event Loop调度。

但它通常小于ASR推理、LLM首Token、TTS首包、数字人推理和视频编码。真正容易造成高延迟的不是“有Orchestrator”，而是错误地逐阶段等待完整结果：

```text
等待完整ASR
→ 等待完整LLM回复
→ 等待完整TTS音频
→ 才开始数字人
```

正确方式是：

```text
ASR final
→ LLM流式Token
→ 按短句提交TTS
→ TTS流式PCM
→ Avatar边接收边推理
```

## 5. 逻辑编排不等于全部数据中转

Orchestrator负责控制和状态，但高频大数据可以直连。

### 5.1 第一阶段：PCM经过Orchestrator

```mermaid
flowchart LR
    Avatar["Avatar Worker"]
    O["Orchestrator"]
    ASR["ASR"]
    LLM["LLM"]
    TTS["TTS"]

    Avatar -->|"麦克风PCM"| O -->|"PCM"| ASR
    ASR -->|"文本"| O
    O <-->|"Token"| LLM
    O -->|"短句"| TTS
    TTS -->|"TTS PCM"| O -->|"PCM"| Avatar
```

优点是取消、追踪和错误处理简单。16 kHz mono int16 PCM约32 KB/s/路，早期由Orchestrator中转通常可接受。

### 5.2 规模增大：控制经过编排，PCM直连

```mermaid
flowchart LR
    Avatar["Avatar Worker"]
    O["Orchestrator"]
    ASR["ASR"]
    LLM["LLM"]
    TTS["TTS"]

    O -->|"Binding / Cancel"| Avatar
    O -->|"Binding / Cancel"| ASR
    O -->|"Binding / Cancel"| TTS
    Avatar -->|"PCM直传"| ASR
    ASR -->|"文本"| O
    O <-->|"Token"| LLM
    O -->|"短句"| TTS
    TTS -->|"PCM直传"| Avatar
```

这会降低Orchestrator带宽和复制，但增加端点鉴权、连接恢复和跨服务取消复杂度。建议在真实并发证明第一种方案成为瓶颈后再采用。

## 6. Orchestrator内部状态

每个活跃Session至少维护：

```text
session_id
pipeline_spec
conversation history
current utterance_id
current generation_id
current ASR stream binding
current LLM request id
current TTS task ids
avatar binding
pending action ids and semantic-action state
cancellation token
timeouts and deadlines
```

热状态和首版对话历史留在当前Orchestrator内存；Session Directory只保存Binding、公开状态、generation和最小错误/恢复标记，不保存完整对话。首版Orc故障时历史允许丢失并显式结束或重建Session；以后增加Conversation Store必须另立数据与隐私ADR。不要每收到一个Token或20 ms PCM就访问Redis。

## 7. 完整打断流程

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant G as Gateway
    participant O as Orchestrator
    participant L as LLM
    participant T as TTS
    participant A as Avatar Worker

    B->>G: POST /api/v1/sessions/{id}/events：INTERRUPT
    G-->>B: 202 Accepted（事件已接收）
    G->>O: Cancel generation=7
    O->>O: generation切换为8
    O->>L: 取消旧LLM请求
    L-->>O: Cancel确认
    O->>T: 取消旧TTS任务
    T-->>O: Cancel确认
    O->>A: Flush generation=7
    A->>A: 清理旧PCM和视频任务
    A-->>O: Flush确认
    O-->>G: interrupt.ack generation=8
    G-->>B: SSE interrupt.ack generation=8
```

所有服务收到旧 `generation_id` 的迟到消息时直接丢弃。只清空某个本地Queue而不取消上游，会导致旧回复再次进入播放链路。

原声和变声直驱Session不进入LLM/TTS Turn取消树；它们没有旧生成回复可打断。浏览器若对这类Pipeline提交`INTERRUPT`，Gateway必须返回明确的模式冲突错误，不能伪造`interrupt.ack`。显式动作使用自己的`action_id`和中断策略，取消或替换动作不等同于递增对话generation。

## 8. Gateway无状态化

多个Gateway可以接受同一Session的后续请求：

```text
创建请求 → Gateway-1
打断请求 → Gateway-3
关闭请求 → Gateway-2
```

它们都查询Session Directory得到同一个：

```text
session-001 → orchestrator-2 + avatar-worker-5
```

因此Gateway可以普通Round Robin。已有WebRTC媒体直接连接Avatar Worker，一个Gateway实例退出不会中断已有媒体连接。

## 9. 当前模块的需求归属

下一代项目全部重新实现，下表只说明旧模块中哪些职责需要在新架构继续存在，不表示复制代码、保持接口兼容或逐文件迁移。

| 旧模块中观察到的职责 | 新项目归属 |
|---|---|
| `app.py`控制接口 | Gateway |
| `SessionManager` | Gateway + Session Directory |
| `RTCManager` | Avatar Media Worker |
| `RtcRecv` / `HumanPlayer` | Avatar Media Worker |
| `llm.py` | Orchestrator中的LLM Client |
| `asr/*` Client逻辑 | Orchestrator或独立Adapter |
| `tts/*` Client逻辑 | Orchestrator或独立Adapter |
| `BaseAvatar`和模型行为 | 全新Avatar Worker契约与选定引擎 |

下一页：[架构 03：资源调度与Session绑定](03-scheduling-bindings.md)。
