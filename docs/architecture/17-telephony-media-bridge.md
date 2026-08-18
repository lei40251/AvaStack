# 规格 17：可选的现有SIP系统与非SIP媒体桥

## 适用条件

本规格不是核心系统必选项。出现以下任一情况时不生成、不部署Bridge：

- SIP客户端或业务前端另外通过普通WebRTC加入AvaStack。
- SIP只负责另一条电话业务，电话音频不进入AvaStack的原声、变声、AI或Avatar媒体流水线。
- 只需要浏览器/SDK数字人通话和LiveKit录制。

只有电话中的上行声音必须作为`EXTERNAL_AUDIO`进入AvaStack，并且原声、变声或TTS输出必须回到原电话媒体时，本页才成为实施和发布门禁。启用与否必须记录D-019 ADR，默认值为关闭；纯`TEXT_INPUT`控制或浏览器另行加入不需要Bridge。

## 已确认边界

首版不部署、不集成 LiveKit SIP。现有 SIP Client、SIP Server继续独立负责：

- `REGISTER/INVITE/ACK/BYE`等全部SIP信令。
- SIP用户认证、号码、拨号规则、呼叫状态和挂断。
- RTP/SRTP收发、编解码协商、DTMF以及必要的NAT处理。

AvaStack不接收SIP报文。启用本扩展时，现有SIP系统通过项目定义的非SIP控制与媒体接口接入AvaStack；由External Audio Bridge把电话音频转换成一个普通LiveKit Participant。

## 目标拓扑

```mermaid
flowchart LR
    Client["JsSIP客户端"] <-->|"SIP over WSS + WebRTC/RTP"| Sip["现有SIP Server和媒体层"]
    Sip -->|"AuthorizeSipCall：gRPC/mTLS"| Gateway["Gateway"]
    Gateway -->|"Session、资源和Room"| Orc["Orchestrator"]
    Sip <-->|"双向PCM流或RTP"| Bridge["External Audio Bridge"]
    Bridge <-->|"LiveKit SDK音频轨"| Room["LiveKit Room"]
    Avatar["Avatar Media Worker"] <-->|"订阅用户音频并发布音视频"| Room
    Room --> Egress["Egress录制"]
```

这里没有`SIP → LiveKit SIP → Room`。电话呼叫在现有SIP系统内终止；AvaStack只看到经过授权的`call_id`、呼叫事件和双向媒体。

首版电话到Bridge必须支持双向音频。数字人视频的终端呈现需要单独冻结：

- SIP客户端同时以普通LiveKit浏览器Participant加入Room，直接看数字人视频；或者
- 现有SIP媒体层支持SIP视频时，由Bridge增加H.264视频RTP转换。

在没有明确SIP视频能力前，不把“数字人视频经SIP回传”写成首版已确认能力。

## 一通电话如何进入AvaStack

```mermaid
sequenceDiagram
    participant C as JsSIP客户端
    participant S as 现有SIP Server
    participant G as Gateway
    participant B as External Audio Bridge
    participant R as LiveKit Room

    C->>S: INVITE数字人业务号码
    S-->>C: 100 Trying
    S->>S: SIP认证、号码和呼叫路由
    S->>G: AuthorizeSipCall(AOR, Call-ID, character, PipelineSpec)
    G->>G: 校验租户、角色、Pipeline、配额和录制权限
    G->>G: 创建Session、Room并预热AI资源
    G-->>S: session_id、bridge_endpoint、media_ticket
    S->>B: OpenTelephonyCall + media_ticket
    B->>G: AttachTelephonyCall，原子消费ticket
    G-->>B: SessionContext
    B->>R: 作为电话Participant加入Room
    R-->>B: Participant加入并就绪
    B-->>S: OpenTelephonyCall确认
    S-->>C: 200 OK + SDP
    C->>S: ACK
    S->>B: 上行PCM/RTP音频
    B->>R: 发布用户音频轨
    R->>B: 订阅数字人/TTS音频轨
    B->>S: 下行PCM/RTP音频
    C->>S: BYE
    S-->>C: 200 OK
    S->>B: CloseTelephonyCall
    B->>R: 离开Room并释放资源
    R-->>B: 离开确认
    B-->>S: CloseTelephonyCall确认
```

Gateway拒绝时，SIP Server不得建立Bridge媒体流，应按原因返回适当SIP错误。Gateway不需要解析INVITE、SDP或RTP。

## Gateway如何鉴权

电话路径有两层准入：

| 层次 | 执行者 | 输入 | 结果 |
| --- | --- | --- | --- |
| SIP身份认证 | 现有SIP Server | REGISTER/INVITE凭据 | 可信AOR、所属租户和呼叫权限 |
| AvaStack业务授权 | Gateway | mTLS调用方身份、AOR、Call-ID、角色和业务参数 | Session及一次性`media_ticket` |

Gateway只相信mTLS认证的SIP Server传来的已认证AOR，不能相信客户端可伪造的`From`号码或显示名称。

一次性媒体许可至少保存：

```text
ticket_hash, session_id, tenant_id, authenticated_aor,
expected_sip_server_id, call_id, character_id,
recording_policy, status=PENDING|CONSUMED|REVOKED|EXPIRED, expires_at
```

约束：

- `media_ticket`至少使用128 bit随机值，存储端只保存哈希。
- 只允许指定External Audio Bridge通过mTLS调用`AttachTelephonyCall`。
- `call_id`、SIP Server身份或租户不匹配时拒绝。
- ticket只能原子消费一次；重放、过期、撤销全部拒绝。
- Bridge鉴权失败时不得加入Room、发布音频或触发任何原声/变声/ASR模型路径。
- Gateway暂时不可用时失败关闭，不能因为是内网流量就默认放行。

相比LiveKit SIP路径，这种方式的业务鉴权更直接：Gateway授权发生在现有SIP Server打开媒体桥之前，而不是等Participant进入Room后补判定。

## 非 SIP 接口选择

具体使用哪种媒体接口取决于现有SIP Server能够输出什么。首选顺序：

### 首选：双向gRPC PCM Streaming

适用于现有SIP媒体层可以提供解码后的PCM：

```proto
service ExternalAudioBridgeService {
  rpc OpenCall(OpenCallRequest) returns (OpenCallResponse);
  rpc StreamAudio(stream TelephonyAudioFrame) returns (stream TelephonyAudioFrame);
  rpc CloseCall(CloseCallRequest) returns (google.protobuf.Empty);
}
```

帧必须包含`session_id`、`call_id`、方向、sequence、单调时间戳、采样率、声道、编码、20ms帧时长和结束标志。队列必须有界；取消、挂断和deadline必须立即向两个方向传播。

优点是AvaStack不需要实现SIP、SDP、G.711/Opus协商和RTP抖动处理。内网音频统一成PCM后，可直接按项目音频契约处理。

### 备选：RTP媒体接口

如果现有SIP系统只能把媒体发送到一个RTP端点，Bridge实现：

- RTP/RTCP端口分配和Call映射。
- G.711/Opus解码、编码和采样率转换。
- sequence/timestamp检查、有界jitter buffer和丢包统计。
- SSRC变化、静音、DTMF、挂断和超时处理。

控制面仍使用gRPC；只有持续媒体使用RTP。Bridge不实现REGISTER、INVITE或号码路由，因此它仍不是新的SIP Server。

部署配置使用单值选择，不同时打开两种媒体入口：

```yaml
external_audio:
  enabled: true
  media_adapter: grpc-pcm   # grpc-pcm | rtp
  bridge_endpoint: dns:///external-audio-bridge:50201
```

现有SIP Server的媒体输出能力确认前，规格默认`grpc-pcm`，但生产冻结必须以真实接口为准。

## Bridge职责和禁止事项

Bridge负责：

- 绑定`call_id ↔ session_id ↔ LiveKit participant_identity`。
- 双向音频格式转换、时间戳、缓冲和背压。
- 把电话用户音频发布到Room，并订阅返回给电话的目标音频轨。
- 处理静音、DTMF、挂断、错误和重连宽限事件。
- 输出RTP/PCM质量、队列帧龄和端到端时延指标。

`AuthorizeSipCall`只允许受信SIP Server创建`input_mode=EXTERNAL_AUDIO`的Pipeline；后续资源语义与浏览器实时音频一致：`BYPASS + PASSTHROUGH`不申请语音模型，`BYPASS + VOICE_CONVERSION`由Avatar Worker持有变声STREAM，`LLM_CHAT + TTS`申请ASR/LLM/TTS。显式`AVATAR_ACTION`仍经Gateway/Orc鉴权，不能通过SIP INFO、DTMF或Room数据消息直接伪造成高优先级动作；若以后把DTMF映射为动作，必须另立受限映射和审计规则。

Bridge禁止：

- 调用LLM、决定角色、选择模型或拥有对话状态机。
- 信任客户端自行提交的`tenant_id`或`session_id`。
- 使用无界队列缓存实时音频。
- 把Room内所有音频混回电话，造成TTS回声或多人隐私泄露。
- 在失败后自动重试非幂等`OpenCall`并创建重复Participant。

## 录制边界

生产LiveKit Profile默认由Egress录制包含数字人的Room。若合规要求保存原始SIP双声道，则由现有SIP系统负责原始通话录音。必须明确一个录制来源为业务主记录；没有审计需求时不要无条件双录，避免存储翻倍和删除策略不一致。

## 失败处理

| 场景 | 处理 |
| --- | --- |
| Gateway拒绝授权 | SIP Server不打开Bridge，返回业务映射的SIP错误 |
| media_ticket过期或重放 | Bridge拒绝OpenCall并审计 |
| Bridge不可用 | 新电话快速失败；不得接通后无限静音等待 |
| Room或AI尚未ready | Gateway暂不返回可用ticket，或SIP Server播放等待音并受超时约束 |
| 上行媒体中断 | 标记电话媒体降级，宽限后关闭Session |
| 下行积压 | 丢弃过期数据并终止异常流，不能无限增加延迟 |
| SIP BYE | 立即取消适用的ASR/LLM/TTS/Voice Conversion/Avatar状态并释放Bridge和Room资源 |

## 必须确认的对接参数

1. 现有SIP Server能否输出双向解码PCM；若能，具体接口和采样率是什么。
2. 如果只能输出RTP，支持PCMA、PCMU、Opus中的哪些编码以及RTP端口分配方式。
3. SIP用户AOR如何映射到`tenant_id`，数字人号码或角色如何映射到`character_id`。
4. SIP Server能否在呼叫路由阶段调用Gateway gRPC/HTTP，并采用失败关闭。
5. 电话终端是否需要数字人视频；通过额外LiveKit WebRTC连接还是SIP视频RTP。
6. 录制由LiveKit Egress、现有SIP系统还是两者分别承担什么法律用途。
