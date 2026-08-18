# 规格 08：服务接口契约

## 契约总则

首版接口采用以下边界：

- 浏览器控制面：HTTPS REST + JSON。
- 浏览器媒体面：由启动 Profile 唯一确定为 aiortc-direct 或 LiveKit-room；客户端不得选择。
- 电话媒体面：不是核心必选能力；只有确认电话原媒体需要进入AI时，才在LiveKit Profile启用External Audio Bridge。
- 内部同步控制：gRPC Unary。
- 内部实时数据：gRPC Streaming。
- 离线长任务：消息队列，不进入实时对话链路。

正式实现必须从 `api/proto/avastack/v1/*.proto` 和 `api/openapi/gateway-v1.yaml` 生成客户端/服务端代码。业务服务不得手写一套字段相似但不兼容的 DTO。

## 通用消息

```proto
syntax = "proto3";
package avastack.v1;

enum InputMode {
  INPUT_MODE_UNSPECIFIED = 0;
  INPUT_MODE_LIVE_AUDIO = 1;
  INPUT_MODE_TEXT = 2;
  INPUT_MODE_EXTERNAL_AUDIO = 3;
}

enum ConversationMode {
  CONVERSATION_MODE_UNSPECIFIED = 0;
  CONVERSATION_MODE_BYPASS = 1;
  CONVERSATION_MODE_LLM_CHAT = 2;
}

enum SpeechOutputMode {
  SPEECH_OUTPUT_MODE_UNSPECIFIED = 0;
  SPEECH_OUTPUT_MODE_PASSTHROUGH = 1;
  SPEECH_OUTPUT_MODE_VOICE_CONVERSION = 2;
  SPEECH_OUTPUT_MODE_TTS = 3;
}

enum MotionMode {
  MOTION_MODE_UNSPECIFIED = 0;
  MOTION_MODE_MANUAL = 1;
  MOTION_MODE_AUDIO_REACTIVE = 2;
  MOTION_MODE_TEXT_SEMANTIC = 3;
  MOTION_MODE_HYBRID = 4;
}

message PipelineSpec {
  InputMode input_mode = 1;
  ConversationMode conversation_mode = 2;
  SpeechOutputMode speech_output_mode = 3;
  MotionMode motion_mode = 4;
  string voice_id = 5;
  string voice_conversion_profile_id = 6;
}

message RequestContext {
  string request_id = 1;
  string trace_id = 2;
  string tenant_id = 3;
  string session_id = 4;
  uint64 generation = 5;
  int64 deadline_unix_ms = 6;
}

message InstanceEndpoint {
  string instance_id = 1;
  string endpoint = 2;
  string model_id = 3;
  string zone = 4;
}

message AudioFormat {
  enum Encoding { ENCODING_UNSPECIFIED = 0; PCM_S16LE = 1; }
  Encoding encoding = 1;
  uint32 sample_rate_hz = 2;
  uint32 channels = 3;
  uint32 frame_duration_ms = 4;
}

message AudioChunk {
  RequestContext context = 1;
  string stream_id = 2;
  uint64 sequence = 3;
  uint64 media_timestamp_samples = 4;
  AudioFormat format = 5;
  bytes pcm = 6;
  bool end_of_stream = 7;
}

enum AvatarActionChannel {
  AVATAR_ACTION_CHANNEL_UNSPECIFIED = 0;
  AVATAR_ACTION_CHANNEL_GESTURE = 1;
  AVATAR_ACTION_CHANNEL_EXPRESSION = 2;
  AVATAR_ACTION_CHANNEL_GAZE = 3;
  AVATAR_ACTION_CHANNEL_POSTURE = 4;
}

enum AvatarActionSource {
  AVATAR_ACTION_SOURCE_UNSPECIFIED = 0;
  AVATAR_ACTION_SOURCE_SYSTEM = 1;
  AVATAR_ACTION_SOURCE_API = 2;
  AVATAR_ACTION_SOURCE_TEXT = 3;
  AVATAR_ACTION_SOURCE_AUDIO = 4;
  AVATAR_ACTION_SOURCE_IDLE = 5;
}

enum AvatarActionInterruptPolicy {
  AVATAR_ACTION_INTERRUPT_POLICY_UNSPECIFIED = 0;
  AVATAR_ACTION_INTERRUPT_POLICY_REPLACE = 1;
  AVATAR_ACTION_INTERRUPT_POLICY_QUEUE = 2;
  AVATAR_ACTION_INTERRUPT_POLICY_BLEND = 3;
  AVATAR_ACTION_INTERRUPT_POLICY_IGNORE_IF_BUSY = 4;
}

message AvatarAction {
  RequestContext context = 1;
  string action_id = 2;
  AvatarActionChannel channel = 3;
  string name = 4;
  float intensity = 5;
  uint64 start_at_media_timestamp_samples = 6;
  uint32 media_timebase_hz = 7;
  uint32 duration_ms = 8;
  uint32 priority = 9;
  uint32 blend_in_ms = 10;
  uint32 blend_out_ms = 11;
  AvatarActionInterruptPolicy interrupt_policy = 12;
  AvatarActionSource source = 13;
}
```

约束：

- `request_id`、`trace_id` 使用 UUIDv7 或等价的全局唯一 ID。
- `generation` 从 1 开始；每次用户打断或新一轮获得控制权时递增。
- 同一个 `stream_id` 内 `sequence` 从 1 单调递增，不得复用。
- `media_timestamp_samples`是该流采样时钟中的累计sample位置，不是跨机器wall clock；接收端用它检测缺口并维持音视频时间轴。
- `deadline_unix_ms` 必须转换为下游 gRPC deadline；下游不能扩大上游剩余时间。
- PCM 字节数必须与格式和帧时长一致。不符合契约时返回 `INVALID_ARGUMENT`。
- `PipelineSpec`四个模式字段都必须显式填写，创建后不可修改；不能用省略字段表示某种隐藏默认路径。
- `AvatarAction.source`和最终`priority`由Gateway/Orc按调用者身份与策略写入，外部客户端不得伪造系统来源或任意提升优先级。

## Gateway 外部API

### 创建会话

```http
POST /api/v1/sessions
Authorization: Bearer <token>
Idempotency-Key: <uuid>
Content-Type: application/json
```

```json
{
  "character_id": "avatar-01",
  "language": "zh-CN",
  "source_type": "browser",
  "pipeline": {
    "input_mode": "live_audio",
    "conversation_mode": "llm_chat",
    "speech_output_mode": "tts",
    "motion_mode": "hybrid",
    "voice_id": "female-01"
  },
  "client_capabilities": {
    "webrtc": true,
    "video_codecs": ["H264"],
    "audio_codecs": ["opus"]
  }
}
```

成功返回 `201 Created`；同一租户和幂等键重复请求返回原结果：

```json
{
  "session_id": "0198...",
  "pipeline": {
    "input_mode": "live_audio",
    "conversation_mode": "llm_chat",
    "speech_output_mode": "tts",
    "motion_mode": "hybrid",
    "voice_id": "female-01"
  },
  "status": "ALLOCATED",
  "expires_at": "2026-08-13T11:00:00Z",
  "media": {
    "transport": "aiortc-direct",
    "offer_url": "/api/v1/sessions/0198.../webrtc/offer",
    "ice_servers": [{"urls": ["turn:turn.internal:3478"]}]
  },
  "avatar": {
    "engine": "wav2lip",
    "capabilities": ["lip_sync"]
  }
}
```

原声直驱使用同一个API，但提交的是另一组`PipelineSpec`：

```json
{
  "character_id": "avatar-01",
  "source_type": "browser",
  "pipeline": {
    "input_mode": "live_audio",
    "conversation_mode": "bypass",
    "speech_output_mode": "passthrough",
    "motion_mode": "audio_reactive"
  },
  "client_capabilities": {
    "webrtc": true,
    "video_codecs": ["H264"],
    "audio_codecs": ["opus"]
  }
}
```

线协议只保存组合式`PipelineSpec`；“原声直驱”“变声驱动”“文本播报”“AI语音对话”和“AI文本对话”只是产品/UI可以使用的预设名称，不能继续扩成互斥大枚举：

| 预设 | input | conversation | speech output | 常用motion |
| --- | --- | --- | --- | --- |
| 原声直驱 | `LIVE_AUDIO` | `BYPASS` | `PASSTHROUGH` | `AUDIO_REACTIVE` |
| 变声驱动 | `LIVE_AUDIO` | `BYPASS` | `VOICE_CONVERSION` | `AUDIO_REACTIVE` |
| 文本播报 | `TEXT` | `BYPASS` | `TTS` | `TEXT_SEMANTIC`或`HYBRID` |
| AI语音对话 | `LIVE_AUDIO` | `LLM_CHAT` | `TTS` | `HYBRID` |
| AI文本对话 | `TEXT` | `LLM_CHAT` | `TTS` | `TEXT_SEMANTIC`或`HYBRID` |

`PipelineSpec`是必填且创建后不可变的业务契约，和部署固定的aiortc/LiveKit媒体Profile正交。首版只允许以下五类基础组合，`LIVE_AUDIO`位置也可在规格17启用后替换为`EXTERNAL_AUDIO`：

| input | conversation | speech output | 含义 |
| --- | --- | --- | --- |
| `LIVE_AUDIO` | `BYPASS` | `PASSTHROUGH` | 原声直驱 |
| `LIVE_AUDIO` | `BYPASS` | `VOICE_CONVERSION` | 变声直驱 |
| `TEXT` | `BYPASS` | `TTS` | 文本播报 |
| `LIVE_AUDIO` | `LLM_CHAT` | `TTS` | AI语音对话 |
| `TEXT` | `LLM_CHAT` | `TTS` | AI文本对话 |

`TTS`必须携带`voice_id`；`VOICE_CONVERSION`必须携带`voice_conversion_profile_id`。`TEXT_SEMANTIC/HYBRID`要求存在文本来源，即`input_mode=TEXT`或`conversation_mode=LLM_CHAT`；纯原声/变声直驱只能选择`MANUAL`或`AUDIO_REACTIVE`。`MANUAL`只关闭自动动作，仍允许经过鉴权的显式`AVATAR_ACTION`。`EXTERNAL_AUDIO`只在受信SDK或规格17的可选电话桥启用时允许。缺失、未知、表外组合、不受当前部署/角色支持或字段冲突必须在分配GPU前返回`INVALID_REQUEST`、`MODEL_NOT_SUPPORTED`或`UNSUPPORTED_ACTION`，不能静默降级成原声或其他路径。

LiveKit 会话返回同一 `media` 字段的另一种判别分支：

```json
{
  "media": {
    "transport": "livekit-room",
    "ws_url": "wss://livekit.internal",
    "room_name": "xa-0198...",
    "participant_token": "<short-lived-jwt>",
    "recording": {"enabled": true}
  }
}
```

LiveKit Token必须绑定`tenant_id`、`session_id/room_name`、唯一participant identity、角色、发布/订阅权限和短TTL。Gateway分别签发浏览器的`controller|viewer` Token和Avatar Worker的`avatar` Token；两者不能复用。首版一个Session同一时刻只允许一个`controller`；Avatar Worker只订阅该identity被授权的麦克风轨，不能订阅Room混音或把viewer音频送入ASR。controller转移必须经Gateway授权、递增控制版本并产生审计事件。

响应中的 `transport` 和 `avatar.engine` 只用于告知客户端当前部署能力；它们由启动 Profile 唯一确定。请求若提交 `media_policy`、`avatar_engine` 或其他基础设施选择字段，必须返回 `INVALID_ARGUMENT`。切换实现需要修改部署 Profile、摘流并重启，不是 Session 操作。

### WebRTC协商

```http
POST /api/v1/sessions/{session_id}/webrtc/offer
Content-Type: application/json
```

请求为 `{"type":"offer","sdp":"..."}`，成功返回 `{"type":"answer","sdp":"..."}`。Gateway 校验身份和会话归属后，将 SDP 定向转发到已绑定 Avatar Worker；不能通过普通负载均衡随机选择 Worker。

### 查询和关闭

```text
GET    /api/v1/sessions/{session_id}
DELETE /api/v1/sessions/{session_id}
```

`DELETE` 必须幂等。首次调用进入 `TERMINATING` 并返回 `202 Accepted`；已结束会话返回 `204 No Content`。浏览器断线不等同于立即删除会话，重连宽限默认 30秒。

### 控制事件

```http
POST /api/v1/sessions/{session_id}/events
```

首版控制事件至少包括：

```json
{"event":"INTERRUPT","client_event_id":"..."}
{"event":"TEXT_INPUT","client_event_id":"...","text":"欢迎来到发布会"}
{
  "event":"AVATAR_ACTION",
  "client_event_id":"...",
  "action": {
    "action_id":"wave-001",
    "channel":"gesture",
    "name":"wave",
    "intensity":0.8,
    "duration_ms":1200,
    "interrupt_policy":"blend"
  }
}
```

Gateway完成鉴权、归属、幂等和模式校验并把事件写入绑定Orc的`SessionEvents`流后，立即返回`202 Accepted`及原`client_event_id`；这只表示事件已接收。处理完成通过SSE发送`interrupt.ack`，不能让HTTP连接等待全部下游取消。

`TEXT_INPUT`是`input_mode=TEXT`的正式生产入口：`conversation_mode=BYPASS`时由Orc直接创建TTS任务，`LLM_CHAT`时先进入LLM再进入TTS；两者都不能绕过Orc直接调用模型。其他输入模式提交文本必须返回`INVALID_REQUEST`。`INTERRUPT`只适用于存在Turn或排队合成输出的组合；纯原声/变声直驱没有旧LLM/TTS generation可打断，必须返回明确模式冲突。

`AVATAR_ACTION`可以叠加在任何Pipeline上，但Gateway必须校验调用者权限、Avatar能力、动作白名单、强度/时长上限和幂等键，再把外部请求规范化成内部`AvatarAction`。客户端不能提交`source`或系统级priority。动作能力不足时返回`UNSUPPORTED_ACTION`，不能接受后静默不执行。

### 浏览器下行事件流

```http
GET /api/v1/sessions/{session_id}/events
Accept: text/event-stream
Last-Event-ID: 42
```

Gateway鉴权并校验Session归属后，连接该Session已绑定Orc的`SessionEvents`流，并转换为SSE。公共事件为`session.state`、`action.ack`、`action.rejected`、`action.completed`、`error`和`session.ended`；存在Turn时增加`turn.state`和`interrupt.ack`，输入经过ASR时增加`asr.partial/asr.final`，启用变声时增加`voice_conversion.state`。不适用的事件不得伪造。每条事件包含单调递增`event_id`、`session_id`、`generation`、服务端时间和类型化payload。

使用Bearer Token时，Web客户端必须通过支持`Authorization`请求头的`fetch()`流式读取SSE；原生`EventSource`只允许用于同站HttpOnly Cookie认证。禁止把access token放入查询参数。ASR partial可以合并旧revision，不能让慢浏览器形成无界队列；终态、错误和打断确认不得被合并。Orc为每个Session保留最近256条或30秒事件（先到者为准）以支持`Last-Event-ID`重连；缺口超出窗口时先发送`session.snapshot`再继续实时事件。SSE只传业务事件，不传PCM、视频帧、SDP或Secret。aiortc和LiveKit Profile必须使用同一SSE契约，不能分别发明DataChannel和房间消息语义。

## ResourceScheduler

```proto
service ResourceSchedulerService {
  rpc AcquireResources(AcquireResourcesRequest) returns (ResourceBindings);
  rpc RenewLease(RenewLeaseRequest) returns (Lease);
  rpc ReleaseLease(ReleaseLeaseRequest) returns (google.protobuf.Empty);
  rpc RegisterInstance(RegisterInstanceRequest) returns (InstanceRegistration);
  rpc Heartbeat(HeartbeatRequest) returns (HeartbeatResponse);
  rpc BeginDrain(BeginDrainRequest) returns (google.protobuf.Empty);
}

enum LeaseScope {
  LEASE_SCOPE_UNSPECIFIED = 0;
  LEASE_SCOPE_SESSION = 1;
  LEASE_SCOPE_STREAM = 2;
  LEASE_SCOPE_TASK = 3;
}

enum ResourceKind {
  RESOURCE_KIND_UNSPECIFIED = 0;
  RESOURCE_KIND_ORCHESTRATOR = 1;
  RESOURCE_KIND_AVATAR = 2;
  RESOURCE_KIND_ASR = 3;
  RESOURCE_KIND_LLM = 4;
  RESOURCE_KIND_TTS = 5;
  RESOURCE_KIND_VOICE_CONVERSION = 6;
}

message ResourceRequirement {
  ResourceKind kind = 1;
  string model_group = 2;
  map<string, string> capabilities = 3;
}

message ResourceBindings {
  string lease_id = 1;
  int64 expires_unix_ms = 2;
  LeaseScope scope = 3;
  string scope_id = 4;
  repeated BoundResource resources = 5;
  string owner_instance_id = 6;
  uint64 owner_epoch = 7;
}

message BoundResource {
  ResourceKind kind = 1;
  InstanceEndpoint endpoint = 2;
}
```

`AcquireResourcesRequest`必须包含`scope`、`scope_id`和一个或多个`ResourceRequirement`。幂等键为`(tenant_id, scope, scope_id, requirement_hash)`：

- Gateway用`SESSION/session_id`申请Orchestrator和Avatar Worker。
- `(LIVE_AUDIO | EXTERNAL_AUDIO) + LLM_CHAT`的Orc用`STREAM/stream_id`申请ASR；`LLM_CHAT`用`TASK/generation_id`申请LLM；任何`TTS`输出用`TASK/synthesis_id`申请TTS。
- `VOICE_CONVERSION`由绑定Avatar Worker用`STREAM/voice_stream_id`申请Voice Conversion实例并直接建立双向PCM流；Worker是该STREAM租约唯一Owner，Orc只接收状态/错误，不中转持续PCM。
- `BYPASS + PASSTHROUGH`不申请ASR、LLM、TTS或Voice Conversion；`TEXT + BYPASS + TTS`只申请TTS TASK。

相同要求的重复请求必须返回仍有效的同一租约；要求冲突返回`ALREADY_EXISTS`。Scheduler创建SESSION租约时把所选Orc写入`owner_instance_id`；Gateway是申请者，可以在启动失败时释放，但不能续租。STREAM/TASK的Owner是实际发起并持有该流/任务的调用者：ASR、LLM和TTS通常为Orc，Voice Conversion为Avatar Worker。`RenewLease`必须校验mTLS工作负载身份、`owner_instance_id`和`owner_epoch`，非Owner返回`PERMISSION_DENIED`。SESSION租约默认60秒并续租；STREAM/TASK租约应覆盖实际生命周期并在完成后立即释放，不能等TTL回收。

实例注册必须上报`instance_id`、服务身份、可达endpoint、模型/引擎版本、能力、总容量、当前占用、draining和最近错误。Scheduler只接受mTLS身份与`instance_id/endpoint`匹配的注册和心跳；不能相信任意Pod自报另一个实例地址。心跳超时后停止新分配，已发租约按故障矩阵处理。

## SessionDirectory

```proto
service SessionDirectoryService {
  rpc CreateSession(SessionRecord) returns (SessionRecord);
  rpc GetSession(GetSessionRequest) returns (SessionRecord);
  rpc CompareAndSetSession(CompareAndSetSessionRequest) returns (SessionRecord);
  rpc PurgeSession(PurgeSessionRequest) returns (google.protobuf.Empty);
}

message PurgeSessionRequest {
  string session_id = 1;
  uint64 expected_version = 2;
}
```

`SessionRecord` 至少包含：

```text
session_id, tenant_id, pipeline_spec, status, version, generation,
session_lease_id, orchestrator endpoint, avatar endpoint,
avatar_session_id, created_at, updated_at, expires_at, purge_after_unix_ms
```

更新必须使用`version`做compare-and-set，防止两个Gateway覆盖状态。外部`DELETE /sessions/{id}`只通过CAS把会话推进到`TERMINATING`，清理完成后保留`TERMINATED`墓碑。`PurgeSession`只接受授权Reaper的mTLS身份，并同时校验`expected_version`、状态为`TERMINATED`且服务端时钟已达到`purge_after_unix_ms`，然后才物理删除。敏感令牌不得直接保存在记录中；只保存短期引用或加密值。

## Orchestrator

```proto
service OrchestratorService {
  rpc StartSession(StartSessionRequest) returns (StartSessionResponse);
  rpc SessionEvents(stream OrchestratorCommand) returns (stream OrchestratorEvent);
  rpc StopSession(StopSessionRequest) returns (google.protobuf.Empty);
}
```

`StartSessionRequest`必须携带不可变的`PipelineSpec`以及SESSION Scope的Orchestrator和Avatar Binding。Orc不得重新选择Avatar，也不得修改已经通过Gateway校验的组合：`(LIVE_AUDIO | EXTERNAL_AUDIO) + LLM_CHAT`按STREAM Scope申请ASR，`LLM_CHAT`按TASK Scope申请LLM，`TTS`按TASK Scope申请TTS；这些资源不能在Session创建时长期占用。`TEXT + BYPASS + TTS`从`TEXT_INPUT`直接创建TTS任务，`TEXT + LLM_CHAT + TTS`先调用LLM再合成；任何文本入口都经过Orc，以维持generation、取消和审计语义。

`PASSTHROUGH`和`VOICE_CONVERSION`的持续PCM不经过Orc：前者由Avatar Worker在本地媒体适配器内闭环，后者由Worker直连Voice Conversion Service。两种`BYPASS`实时音频路径不创建Turn；Orc仍维护Session生命周期、公开状态、租约、显式`AVATAR_ACTION`和错误事件。包含文本输入、LLM或TTS生成输出的路径创建Turn，并使用统一generation隔离迟到结果。Orc内的Action Planner可把文本语义转换为`AvatarAction`，但不能绕过Worker动作仲裁器直接控制引擎。`SessionEvents`只传递适用于当前Pipeline的控制、动作状态、字幕、错误和结束事件，不承载PCM或视频帧。

Orc 必须验证：绑定的 `session_id`、`lease_id` 有效，所有 endpoint 属于预期服务身份，音频格式满足契约。

Gateway为每个活跃Session持有到绑定Orc的一条`SessionEvents`双向流，与浏览器SSE连接数解耦：命令方向承载`INTERRUPT`/`TEXT_INPUT`等控制事件，事件方向承载字幕、状态、错误与结束。浏览器SSE断开不影响该流；Orc重启导致流断开时，按规格09的Orc故障语义结束或重建会话并向浏览器发送明确事件。

## ASR

```proto
service AsrService {
  rpc Recognize(stream AsrStreamRequest) returns (stream AsrStreamEvent);
}

message AsrStreamRequest {
  oneof message {
    AsrStart start = 1;
    AudioChunk audio = 2;
    AsrControl control = 3;
  }
}

message AsrStreamEvent {
  RequestContext context = 1;
  string utterance_id = 2;
  uint64 revision = 3;
  oneof event {
    Transcript transcript = 4;
    SpeechBoundary speech_boundary = 5;
  }
}

message Transcript {
  string text = 1;
  bool is_final = 2;
  float confidence = 3;
  int64 begin_ms = 4;
  int64 end_ms = 5;
}

message SpeechBoundary {
  enum Type { TYPE_UNSPECIFIED = 0; SPEECH_START = 1; SPEECH_END = 2; }
  Type type = 1;
  int64 at_ms = 2;
}
```

ASR输入固定为PCM S16LE、16 kHz、单声道、20 ms帧。ASR Service/Runtime负责已建立流内的VAD和端点检测，输出`SPEECH_START/SPEECH_END`；Orc消费边界事件驱动Turn和打断。partial可以修订，`revision`必须递增；同一`utterance_id`只能产生一个final，Orc只将final提交给LLM。ASR STREAM租约跟随麦克风媒体轨或识别流生命周期，普通静音不关闭并重新分配流。

`AsrService`是集群内唯一ASR接口。其内部使用每条gRPC流对应一条localhost FunASR WebSocket：PCM使用binary message，partial/final使用JSON；取消或deadline必须关闭对应WebSocket。FunASR原生协议不进入Orc或公共proto。

## LLM

```proto
service LlmService {
  rpc Generate(GenerateRequest) returns (stream GenerateEvent);
  rpc Cancel(CancelGenerationRequest) returns (google.protobuf.Empty);
}

message GenerateEvent {
  RequestContext context = 1;
  uint64 sequence = 2;
  oneof payload {
    string text_delta = 3;
    Usage usage = 4;
    Finish finish = 5;
  }
}
```

首版对话历史由绑定Orc在Session生命周期内以内存标准消息列表持有并随请求传入；不生成独立Conversation Store，也不持久化完整对话。Orc故障导致Session重建时历史允许丢失并必须显式通知客户端，不能由LLM Worker进程内缓存静默恢复。以后需要跨会话或故障恢复历史时必须新增数据、隐私和留存ADR。`sequence`保证token事件有序；取消后不得继续发送当前generation的有效delta。

`LlmService`内部通过localhost OpenAI兼容HTTP调用vLLM/SGLang，`stream=true`并读取SSE。HTTP/SSE字段只存在于适配层；取消项目gRPC时必须关闭上游HTTP流，迟到token不得转发。

## TTS

```proto
service TtsService {
  rpc Synthesize(SynthesizeRequest) returns (stream AudioChunk);
  rpc Cancel(CancelSynthesisRequest) returns (google.protobuf.Empty);
}
```

每个 `SynthesizeRequest` 对应一个完整但较短的分句，携带 `synthesis_id`、`voice_id`、文本、语速和目标 AudioFormat。首版输出固定 PCM S16LE、24 kHz、单声道、20 ms帧。

Orc 可以并行准备下一分句，但默认只允许一个分句向 Avatar 播放，保证语序。输出块必须按 `sequence` 排列，结束块设置 `end_of_stream=true`。

`TtsService`默认在进程内加载CosyVoice，并调用所冻结版本的Python流式推理生成器，把原生音频块规范化为项目PCM格式。gRPC取消、deadline和generation失效必须停止读取生成器并禁止继续发布；若底层内核不可立即取消，适配层仍要丢弃迟到结果并尽快释放资源。CosyVoice Python API变化不能改变项目`TtsService`契约。

首版不假设存在一个稳定的“CosyVoice官方gRPC服务器”。如果未来采用经验证的独立Runtime，必须通过ADR记录其准确版本、原生协议、额外时延和取消语义，再替换本进程内适配器。

## Voice Conversion

```proto
service VoiceConversionService {
  rpc Convert(stream VoiceConversionRequest) returns (stream AudioChunk);
}

message VoiceConversionRequest {
  oneof payload {
    VoiceConversionStart start = 1;
    AudioChunk audio = 2;
    VoiceConversionControl control = 3;
  }
}
```

Avatar Worker是变声流的调用方和STREAM租约Owner。`start`携带`voice_stream_id`、`voice_conversion_profile_id`、输入输出格式和当前generation；后续输入固定为PCM S16LE、16 kHz、单声道、20 ms帧，输出固定为PCM S16LE、24 kHz、单声道、20 ms帧。服务必须保留逻辑`sequence`与连续媒体时间轴；采样率改变时按输出timebase显式换算`media_timestamp_samples`，不能把wall clock写入媒体时间戳。

每个Convert流有独立变声状态、有限输入/输出缓冲、背压、deadline和取消。Worker必须用Voice Conversion返回的同一份24 kHz PCM同时派生口型/音频动作特征并发布下行音频，禁止使用变声前音频算口型、再播放变声后音频。generation失效时Worker关闭Convert流、丢弃迟到输出并释放STREAM租约。当前部署不支持指定profile时返回`MODEL_NOT_SUPPORTED`，不能静默回退为原声。

## Avatar Worker内部MediaAdapter

媒体抽象属于Avatar Media Worker内部，不是额外的网络微服务，也不生成`media.proto`：

```python
class MediaAdapter(Protocol):
    async def create_session(self, spec: MediaSessionSpec) -> MediaDescriptor: ...
    async def subscribe_audio(self, session_id: str) -> AsyncIterator[AudioFrame]: ...
    async def publish_audio(self, session_id: str, frames: AsyncIterator[AudioFrame]) -> None: ...
    async def publish_video(self, session_id: str, frames: AsyncIterator[VideoFrame]) -> None: ...
    async def interrupt(self, session_id: str, generation: int) -> None: ...
    async def close_session(self, session_id: str, reason: str) -> None: ...
```

实现规则：

- `AiortcAdapter`在Avatar Worker内持有PeerConnection，适合开发和一对一无录制会话。
- `LiveKitAdapter`内置LiveKit客户端SDK，让同一个Avatar Worker加入Gateway创建的房间、订阅目标用户音频并发布数字人音视频，不再另设职责重叠的AI Media Agent，也不在Worker中运行LiveKit Server。
- 多人房间只订阅Session记录中当前controller的麦克风轨；viewer默认没有发布驱动AI音频的权限。
- `LIVE_AUDIO`或`EXTERNAL_AUDIO`由Worker按实际采样率解码，并通过每Session独立的有状态重采样器规范化为16 kHz、单声道、20 ms PCM；`TEXT`不订阅上行音频。
- `PASSTHROUGH`在Worker内从规范化音频派生口型/音频动作特征，并沿同一媒体会话发布同源原声；`VOICE_CONVERSION`由Worker把规范化PCM直送Voice Conversion Service，再用返回的同一份变声音频派生特征和发布；`(LIVE_AUDIO | EXTERNAL_AUDIO) + LLM_CHAT`才把规范化PCM交给Orc/ASR。
- TTS和Voice Conversion到Worker都保持24 kHz PCM主时间轴；Worker在进程内按AvatarEngine需要派生特征采样率，同时使用主时间轴发布音频。音频、口型、自动动作和视频通过共同时间基准同步。
- `interrupt`必须原子提升当前generation、丢弃旧generation待播放音频/视频并等待发送队列flush；它与AvatarEngine的推理取消都必须完成。
- Orc 只接收标准 PCM、字幕、参与者和打断事件，不引用 aiortc Track 或 LiveKit SDK 类型。
- 两个可构建实现必须通过相同Worker契约测试，但同一运行部署只实例化其中一个实现。

## 可选External Audio Bridge与Gateway

现有 SIP 客户端和 SIP Server继续拥有注册、号码、呼叫路由和SIP信令。首版不部署LiveKit SIP。若SIP客户端或业务前端直接通过普通WebRTC加入AvaStack，电话原媒体不进入AI，本节能力不生成也不启动。

只有业务确认电话上行必须进入ASR、TTS必须回到原电话时，才启用External Audio Bridge，把现有SIP媒体层输出的双向PCM或RTP转换为LiveKit Participant音频轨。

启用扩展后，业务端需要在呼叫前预热时，可以调用`POST /api/v1/call-authorizations`。标准SIP流程则由现有SIP Server在完成SIP认证后调用内部授权接口。Gateway创建Session、Room与短期一次性`media_ticket`；External Audio Bridge打开媒体前原子消费。过期、重放、SIP Server或Call-ID不匹配时不得加入Room或启动AI。

标准SIP客户端无需调用HTTP接口时，现有SIP Server可以在完成SIP Digest认证后直接调用内部接口：

```proto
service ExternalAudioAuthorizationService {
  rpc AuthorizeSipCall(AuthorizeSipCallRequest) returns (CallRoute);
  rpc AttachTelephonyCall(AttachTelephonyCallRequest) returns (SessionContext);
  rpc RevokeCallAuthorization(RevokeCallAuthorizationRequest) returns (google.protobuf.Empty);
}
```

`AuthorizeSipCallRequest`必须包含经过SIP Server认证的AOR、SIP Call-ID、租户映射、目标角色和录制请求；调用方必须是mTLS认证的SIP Server身份。`CallRoute`返回`session_id`、External Audio Bridge端点、短期`media_ticket`、音频格式和过期时间。

LiveKit的`participant_joined/left`等签名Webhook只用于状态同步、审计和补偿，必须幂等处理，不能作为首次准入依据。完整协议见[规格 17](17-telephony-media-bridge.md)。

## AvatarWorker

```proto
service AvatarWorkerService {
  rpc CreateAvatarSession(CreateAvatarSessionRequest) returns (CreateAvatarSessionResponse);
  rpc Drive(stream AvatarDriveRequest) returns (stream AvatarDriveEvent);
  rpc CloseAvatarSession(CloseAvatarSessionRequest) returns (google.protobuf.Empty);
}

message AvatarDriveRequest {
  oneof payload {
    AudioChunk audio = 1;
    AvatarAction action = 2;
    AvatarControl control = 3;
  }
}

message AvatarDriveEvent {
  RequestContext context = 1;
  string action_id = 2;
  oneof event {
    AvatarActionAccepted action_accepted = 3;
    AvatarActionRejected action_rejected = 4;
    AvatarActionCompleted action_completed = 5;
    AvatarWorkerState state = 6;
  }
}
```

`CreateAvatarSessionRequest`必须携带不可变的`PipelineSpec`，但不携带引擎或媒体后端选择；Worker进程由启动Profile唯一确定实现。响应必须返回当前角色/引擎真实支持的能力集合，例如`lip_sync`、`gesture`、`expression`、`gaze`、`posture`、`audio_reactive`和`text_semantic`。Gateway在成功创建外部Session前校验请求的motion与动作需求；能力不足返回`MODEL_NOT_SUPPORTED`或`UNSUPPORTED_ACTION`，不能接受后静默忽略。

LiveKit Profile下，Gateway在内部mTLS请求的`livekit_join`字段中提供`ws_url`、`room_name`、独立的短期Avatar Participant Token、当前`controller_identity`和`controller_version`；aiortc Profile下该字段必须为空。Token字段标记为敏感且禁止写日志，Worker不读取LiveKit API key/secret。Worker是实时渲染、编码、媒体会话和音视频时钟的唯一所有者，整个会话固定到同一实例。

`Drive`的数据源必须与Pipeline严格匹配：`TTS`接收Orc输出的AudioChunk；`PASSTHROUGH`只使用本地MediaAdapter订阅的原声，Orc发送AudioChunk时返回`FAILED_PRECONDITION`；`VOICE_CONVERSION`只使用Worker直连Convert流的输出，Orc发送TTS音频或第二驱动源时同样拒绝。AudioChunk的generation小于Worker当前generation时必须丢弃。`AvatarAction`可叠加在任意Pipeline上；`AvatarControl`承载取消、关闭等系统控制，纯原声/变声直驱没有生成Turn时不得伪造LLM/TTS打断确认。

自动和显式动作统一收敛为`AvatarAction`：Worker从最终实际发布的PCM/韵律本地生成`AUDIO`来源动作，Orc Action Planner从输入文本或LLM输出生成`TEXT`来源动作，Gateway鉴权后的接口控制生成`API`来源动作，Worker可生成最低优先级`IDLE`动作。Worker按动作channel独立仲裁，固定优先级为系统/安全 > 显式API > 文本语义 > 音频反应 > 空闲；同级再按priority、媒体时间戳和action_id确定顺序。口型使用独立通道，在手势、表情和视线动作执行时继续推进；互斥动作按`interrupt_policy`执行替换、排队、融合或忙时忽略，并产生accepted/rejected/completed事件。

Avatar Worker进程内直接加载选中的Ditto或Wav2Lip引擎（Mock/CI加载Test Engine），并由启动组合根从受限Provider注册表装配aiortc或LiveKit MediaAdapter，不定义`Avatar Worker → Avatar Runtime`网络协议。Worker业务核心只依赖统一接口，不出现`if media_backend == ...`的Session流程分支。推理Tensor/原始视频帧不得默认通过HTTP、WebSocket或gRPC复制到另一个服务器；若未来采用CUDA IPC/共享内存Runtime，必须另立ADR并保持本接口不变。

首版 WebRTC 必须支持：

- 下行 H.264视频，720p/25 FPS目标，可按网络反馈降低码率或分辨率。
- 下行 Opus音频。
- aiortc-direct上行Opus由Avatar Worker解码；LiveKit-room上行由同一Worker的LiveKitAdapter订阅并解码。两者都必须执行上文的16 kHz规范化。首版PCM可经Orc转给已绑定ASR，压测证明成为瓶颈后才启用Worker到ASR直连。Gateway不转发持续PCM。
- 浏览器`getUserMedia`默认请求`echoCancellation: true`、`noiseSuppression: true`和`autoGainControl: true`，并上报浏览器实际生效设置。能力缺失时必须产生可诊断告警；不能声称服务端自动获得AEC。双讲验收必须证明播放TTS时用户插话可以触发打断，而纯TTS回声不会被识别为新用户语音。
- aiortc开发Profile首版固定为non-trickle ICE：客户端和Worker完成候选收集后通过完整SDP offer/answer协商；同一offer接口允许携带`ice_restart=true`重新协商。LiveKit Profile使用其SDK内建的trickle ICE和重连机制。后续若给aiortc增加trickle ICE，必须新增版本化信令接口，不能靠未记录的DataChannel消息实现。

## 标准元数据和观测

每个内部 RPC 必须传播 `traceparent`、服务身份和剩余 deadline。日志字段至少包括：

```text
timestamp, level, service, instance_id, trace_id, request_id,
tenant_id, session_id, generation, operation, duration_ms,
grpc_code/http_status, error_code
```

不得在常规日志中写入 `pcm`、SDP凭据、Authorization、完整提示词和完整回复。

## 契约冻结条件

接口进入实现前必须：

1. protobuf 和 OpenAPI 可以通过格式、lint 和 breaking-change检查。
2. 为每个服务生成至少一种服务端桩和客户端桩。
3. Mock 服务通过所有契约测试。
4. aiortc-direct与LiveKit-room都通过Avatar Worker的MediaAdapter契约；每个部署只实例化一种路径。
5. 确认实际模型支持规定的采样率；不支持时在适配器边界重采样，不修改跨服务格式。
6. SSE事件、VAD边界、AEC双讲、租约唯一Owner和Session墓碑语义通过对应契约测试。
7. 所有允许和禁止的`PipelineSpec`组合均有表驱动测试；TTS和Voice Conversion的驱动源不会混用。
8. 变声输出的同一份PCM驱动口型并发布音频，文本/音频自动动作与显式动作通过统一`AvatarAction`完成能力校验、幂等和确定性仲裁。

状态和错误语义见[规格 09：状态与错误](09-state-errors.md)，验证编号见[规格 11：验证与验收](11-verification-plan.md)。
