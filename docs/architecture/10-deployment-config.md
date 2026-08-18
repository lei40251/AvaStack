# 规格 10：部署、配置与运维契约

## 服务清单

新项目必须支持下表中的部署单元；Gateway到Avatar Worker为核心服务，LiveKit/Egress、持久存储、TURN和External Audio Bridge按Profile条件启动。External Audio Bridge只有D-019确认后才生成代码和部署模板。

| 服务 | 默认端口 | GPU | 是否持有实时状态 | 开发副本 |
| --- | ---: | --- | --- | ---: |
| gateway | 8080 HTTP | 否 | 否 | 1 |
| orchestrator | 50051 gRPC | 否 | 是，按Session | 1 |
| resource-scheduler | 50052 gRPC | 否 | 租约状态 | 1 |
| session-directory | 50053 gRPC | 否 | Valkey/Redis适配 | 1 |
| asr-service | 50101 gRPC | 是 | 按ASR流 | 1或Mock |
| llm-service | 50102 gRPC | 是 | 按生成请求 | 1或Mock |
| tts-service | 50103 gRPC | 是 | 按合成任务 | 1或Mock |
| avatar-worker | 50104 gRPC + 所选媒体端口 | 是 | 按Session渲染、编码和媒体 | 1或Mock |
| voice-conversion-service | 50105 gRPC | 是 | 按连续变声流 | 按Profile为1或Mock |
| livekit-server | 7880 TCP信令、7881 TCP ICE、7882 UDP mux或配置的UDP范围 | 否 | Room/Participant | livekit Profile为1 |
| livekit-egress | 内部服务 | 否/可选GPU | 录制任务 | livekit录制Profile为1 |
| external-audio-bridge | 50201 gRPC + 可选RTP范围 | 否 | 按外部Call | 仅确认电话原媒体进入AI时为1 |
| valkey/redis | 6379 | 否 | 会话/租约 | 1 |
| postgres | 5432 | 否 | 持久配置、审计和录制索引 | Mock可省；生产录制为1套HA |
| object-storage | 实现定义 | 否 | 录制、角色和离线产物 | 启用录制/资产时为1套 |
| turn | 3478 UDP/TCP、5349 TLS | 否 | 分配状态 | 1 |
| otel-collector | 4317 gRPC | 否 | 遥测缓冲 | 1 |

端口是容器内默认值，可通过环境配置覆盖；服务发现使用逻辑名，业务代码不得依赖具体IP。

生产浏览器HTTPS由Envoy Gateway/Gateway API入口在443端口终止TLS并把已验证流量转发到Gateway的8080内部HTTP端口；WebRTC的DTLS-SRTP和TURN TLS不经过该HTTP入口。若企业入口整体替换Envoy，必须通过ADR保留相同证书、身份头清洗和路由边界。

## 配置Schema

所有服务使用同一分层规则：基础YAML + Profile YAML + 环境变量/Secret覆盖。启动时必须进行强类型校验，未知键默认报错。

```yaml
profile: prod-livekit

app:
  environment: prod
  instance_id: auto
  log_level: INFO

grpc:
  listen: 0.0.0.0:50051
  max_message_bytes: 4194304
  keepalive_time_ms: 30000
  keepalive_timeout_ms: 10000

services:
  scheduler: dns:///resource-scheduler:50052
  session_directory: dns:///session-directory:50053
  voice_conversion: dns:///voice-conversion-service:50105

scheduler:
  implementation: dynamic
  bindings: {}

storage:
  realtime_url: redis://valkey:6379/0
  metadata_dsn_file: /run/secrets/postgres-dsn
  object_store_endpoint: https://object-storage.internal
  recording_bucket: avastack-recordings

session:
  allocation_timeout_ms: 10000
  connect_timeout_ms: 30000
  idle_timeout_ms: 300000
  reconnect_grace_ms: 30000
  shutdown_timeout_ms: 5000

lease:
  ttl_ms: 60000
  renew_interval_ms: 20000

audio:
  asr_sample_rate_hz: 16000
  avatar_sample_rate_hz: 24000
  channels: 1
  frame_duration_ms: 20

webrtc:
  bind_host: 0.0.0.0
  public_mode: advertised
  video_codec: H264
  width: 1280
  height: 720
  fps: 25
  min_bitrate_bps: 300000
  start_bitrate_bps: 1500000
  max_bitrate_bps: 4000000
  ice_transport_policy: all
  ice_servers: []

livekit:
  ws_url: wss://livekit.internal
  server_api_url: https://livekit.internal
  server_config_file: /etc/livekit/livekit.yaml
  api_key_file: /run/secrets/livekit-api-key
  api_secret_file: /run/secrets/livekit-api-secret

runtime:
  execution: containers
  media_backend: livekit
  avatar_engine: ditto

accelerator:
  required: true
  visible_devices: auto

security:
  internal_mtls: true

auth:
  implementation: oidc
  issuer: https://id.internal

network:
  allow_public_egress: false

features:
  voice_conversion: true
  text_input: true
  avatar_action: true
  audio_reactive_motion: true
  text_semantic_motion: true
  external_audio_ingress: false
  recording: false
  multi_participant: false

external_audio:
  media_adapter: grpc-pcm
  bridge_endpoint: dns:///external-audio-bridge:50201
  frame_duration_ms: 20

observability:
  otlp_endpoint: dns:///otel-collector:4317
  metrics_listen: 0.0.0.0:9090
```

环境变量使用双下划线表示层级，例如 `AVASTACK__SESSION__IDLE_TIMEOUT_MS`。Secret只能通过文件挂载或Secret引用注入，不允许把值打印到启动日志。

仓库中的`config/schema.json`必须覆盖上述全部顶层键以及Profile使用的所有子键；本页示例不是允许“另加未知字段”的豁免。`runtime.execution`只允许`containers | wsl-processes`，`auth.implementation`只允许批准的OIDC实现或`dev-oidc`，后者与`accelerator.required=false`、`avatar_engine=test`一样只能出现在Mock/CI Profile。`network.allow_public_egress=false`是所有运行Profile默认值。

`livekit`段只在`media_backend=livekit`时允许且必须存在。`server_config_file`由部署启动器或LiveKit Server消费；API key/secret文件只挂载给Gateway和LiveKit Server，不挂载给Avatar Worker、Orc或模型Service。Avatar Worker读取`ws_url`，并在创建Session时接收Gateway签发的受限短期Participant Token。`media_backend=aiortc`时这些字段和LiveKit进程都不得激活。

`PipelineSpec`不是部署配置字段，而是创建Session时必填的业务契约；同一套`aiortc`或`livekit`部署通过`features`和已注册Worker能力声明自己支持哪些组合。部署Profile不得设置隐藏默认值替客户端补选输入、对话、语音输出或动作策略，也不得把产品预设名称写成线协议枚举。Gateway必须在分配GPU前把Pipeline与部署能力、角色能力交叉校验；不支持时明确失败，不能静默降级。关闭`voice_conversion`时不启动对应Service，任何`VOICE_CONVERSION`请求返回`MODEL_NOT_SUPPORTED`。

`dns:///tts-service:50103`是gRPC target URI，不是HTTP URL，也不是“DNS协议调用模型”。其中`dns`表示使用gRPC DNS resolver，空authority形成三个斜杠，`tts-service:50103`是要解析的服务名和端口；真正承载的仍是gRPC over HTTP/2，并在生产使用mTLS。Docker Compose和Kubernetes都可以把`tts-service`注册成内部服务名。

通用服务名只用于无状态控制服务或开发Static Scheduler。生产模型流由Scheduler按Scope返回本次STREAM/TASK绑定的具体Worker实例endpoint，实际租约Owner必须调用该endpoint：ASR/LLM/TTS通常为Orc，Voice Conversion为Avatar Worker；它们不能重新调用普通Service地址随机选择实例。若endpoint仍使用DNS，应是可定位到已绑定实例的稳定Pod/实例DNS名，而不是会返回整个Service实例池的普通地址。

## 模型Service、Worker实例与Runtime边界

术语统一如下：ASR/LLM/TTS/Voice Conversion使用`Service`表示模型适配服务；`asr-7`表示一个实例，`FunASR Runtime`表示该实例拥有的推理运行时。Voice Conversion虽然持有每条Convert流的音色状态，但不拥有浏览器媒体会话；数字人使用`Avatar Media Worker`，因为它按Session持有渲染、编码、动作和媒体状态。不能为了名称统一而掩盖这些实例的状态差异。

Gateway和Orc绝不导入模型库、加载权重或调用模型原生协议。ASR、LLM、TTS、Voice Conversion和Avatar各自只有一个项目网络边界；每个副本拥有自己的模型Runtime和权重，不默认跨服务器再调用另一个共享Runtime。Orc内的Action Planner只做文本到受限动作意图的业务映射，不加载Avatar模型，也不直接调用引擎私有API。

首版冻结为：

| 逻辑服务 | Pod/服务器内部 | Service到Runtime协议 | 集群内唯一暴露接口 |
| --- | --- | --- | --- |
| ASR Service | 项目ASR适配层 + FunASR Runtime | WebSocket双向流：上行二进制PCM、下行JSON partial/final | `AsrService`双向gRPC Streaming |
| LLM Service | 项目LLM适配层 + vLLM/SGLang | OpenAI兼容HTTP POST + SSE token流 | `LlmService`服务端gRPC Streaming |
| TTS Service | 进程内加载CosyVoice | Python流式推理生成器，无第二个网络协议 | `TtsService`服务端gRPC Streaming |
| Voice Conversion Service | 进程内加载冻结的流式变声模型/Runtime | Python/CUDA流式推理或经ADR确认的localhost协议 | `VoiceConversionService`双向gRPC Streaming |
| Avatar Media Worker | 进程内集成Ditto或Wav2Lip及aiortc/LiveKit适配器 | 进程内Python/CUDA调用，无第二个模型网络协议 | `AvatarWorkerService`gRPC控制；Worker直接终止或发布媒体 |

适配层与Runtime属于同一个部署、调度、伸缩和健康单元。ASR和LLM Runtime端口只监听loopback，不通过Kubernetes Service暴露；TTS、Voice Conversion和Avatar默认进程内集成各自模型Runtime。这样保留统一业务协议，同时避免跨节点Runtime调用和没有依据的额外服务。

只有已经存在且必须复用的企业级共享推理平台，才能通过ADR例外改为跨服务器Runtime；首版不为这个尚不存在的场景增加通用远程后端。

### ASR Service到FunASR

默认地址：`ws://127.0.0.1:10095`。一个项目`Recognize` gRPC流对应一个FunASR WebSocket连接：

```text
AsrStreamRequest.start  -> FunASR启动JSON
AudioChunk.pcm          -> WebSocket binary message
FunASR partial/final    -> AsrStreamEvent JSON映射
gRPC cancel/deadline    -> 立即关闭对应WebSocket
```

Service负责采样率、20ms帧、utterance/revision和错误码转换，FunASR原生JSON不得泄露给Orc。禁止多个电话/浏览器会话复用同一个WebSocket。

实现基线参考[FunASR实时服务官方说明](https://github.com/modelscope/FunASR/blob/main/runtime/docs/SDK_tutorial_online.md)。

### LLM Service到vLLM或SGLang

默认地址：`http://127.0.0.1:8000/v1/chat/completions`，使用OpenAI兼容HTTP请求并设置`stream=true`；响应为SSE token流：

```text
GenerateRequest         -> HTTP POST JSON
SSE data: delta         -> GenerateEvent.text_delta
SSE usage/finish/DONE   -> Usage和Finish
Cancel/deadline         -> 关闭HTTP响应体并取消上游请求
```

连接使用进程级异步HTTP连接池，不为每个token新建请求。LLM Service负责项目提示词、参数白名单、停止条件、usage和错误映射；Orc不直接依赖OpenAI DTO。

实现基线参考[vLLM OpenAI兼容服务官方文档](https://docs.vllm.ai/en/latest/serving/openai_compatible_server/)。若最终选择SGLang，必须通过相同项目契约测试再替换Runtime。

### TTS Service到CosyVoice

默认使用同进程CosyVoice Python流式推理接口。一个`SynthesizeRequest`对应一个生成器生命周期，返回连续PCM块：

```text
文本、voice_id、语速     -> CosyVoice Python流式推理调用
生成器音频块             -> 项目AudioChunk(sequence, pcm)
生成器结束               -> end_of_stream=true
Cancel/deadline          -> 停止读取、丢弃迟到结果并释放上下文
```

TTS Service负责音色资产授权、采样率/声道规范化、20ms分帧、sequence和首音指标。若选定CosyVoice版本的Python API发生变化，只修改本地适配层，不改变项目`TtsService`。

实现基线参考[CosyVoice官方Runtime](https://github.com/FunAudioLLM/CosyVoice)。

### Voice Conversion Service

每个`Convert`双向gRPC流对应一个独立变声上下文。Avatar Worker发送16 kHz单声道20 ms PCM，Service返回24 kHz单声道20 ms PCM，并维护连续sequence、输出采样timebase和取消语义。具体模型、权重、许可证和原生Runtime尚需在模型决赛中冻结；在此之前Mock必须实现正式协议和故障注入，生产Profile不得用“未配置时回传输入音频”冒充变声。Worker是调用方和租约Owner，并用返回的同一份PCM驱动口型与音频发布。

### Avatar Media Worker到Ditto或Wav2Lip

Avatar没有第二个“模型服务器”连接。选中的引擎和媒体适配器作为Avatar Worker进程内依赖加载，使用Python对象、Tensor/CUDA buffer和编码器直接传递数据：

```text
AvatarWorker.Drive -> 引擎推理API -> GPU Tensor/视频帧 -> 编码器 -> MediaAdapter
```

原因是实时视频帧体积和帧率远高于文本/PCM，把原始帧再通过HTTP、gRPC或WebSocket跨进程会增加复制、排队和时延。若未来使用独立C++/TensorRT Runtime，应优先CUDA IPC或共享内存，并单独ADR和压测，不能默认改成跨服务器视频帧RPC。

选用Ditto时参考[Ditto官方推理代码](https://github.com/antgroup/ditto-talkinghead)，但项目必须自己实现并冻结`AvatarService`生命周期、动作和取消契约。

### Runtime配置和网络约束

```yaml
model_runtimes:
  asr:
    protocol: websocket
    endpoint: ws://127.0.0.1:10095
  llm:
    protocol: openai-sse
    endpoint: http://127.0.0.1:8000/v1/chat/completions
  tts:
    protocol: in-process-python
  voice_conversion:
    protocol: in-process-python
  avatar:
    protocol: in-process
```

- Kubernetes中，ASR/LLM适配层和Runtime是同一Pod的两个容器并共享loopback；TTS Service、Voice Conversion Service和Avatar Worker各是一个模型主进程，分别直接加载CosyVoice、冻结的变声模型和Avatar引擎。
- Compose开发Profile可以在同一模型容器启动适配层与Runtime两个受监督进程；若拆成两个Compose service，endpoint改成仅开发网络可见的Runtime服务名，业务代码不变。
- ASR/LLM Runtime监听端口不得创建Ingress、NodePort、LoadBalancer或普通集群Service；NetworkPolicy拒绝其他Pod直接访问。
- loopback内部连接不另做mTLS；Pod外只暴露项目gRPC端口并使用mTLS。
- Runtime退出、模型未加载或warm-up失败时，对应Service readiness必须失败，Scheduler不得分配新任务。

## 开发Profile

开发必须支持以下三种模式：

- `dev-wsl-mock`：Windows + WSL2无GPU基线；Compose启动Valkey/Web，WSL监督器启动协议兼容Mock应用进程和aiortc。
- `dev-wsl-livekit-mock`：同一台无GPU机器上的房间集成模式；用同一套Mock和Test Avatar，额外启动一个锁定版本的WSL本机LiveKit Server，且不启动Egress、TURN、SIP或真实模型。
- `local-gpu-aiortc`：ASR、LLM、TTS、Avatar各一个真实实例，媒体后端为aiortc，Static Scheduler返回固定端点。

三种模式使用同一个 Gateway、Orc、protobuf、状态机和 Session Directory。禁止出现 `if dev: import model_class` 直接绕过RPC的路径。

个人开发默认：

```yaml
scheduler:
  implementation: static
  bindings:
    orchestrator: 127.0.0.1:50051
    avatar: 127.0.0.1:50104
    asr: 127.0.0.1:50101
    llm: 127.0.0.1:50102
    tts: 127.0.0.1:50103
    voice_conversion: 127.0.0.1:50105
storage:
  realtime_url: redis://127.0.0.1:6379/0
security:
  internal_mtls: false
webrtc:
  bind_host: 0.0.0.0
  public_mode: wsl-localhost
runtime:
  execution: wsl-processes
  media_backend: aiortc
  avatar_engine: test
accelerator:
  required: false
  visible_devices: none
auth:
  implementation: dev-oidc
  issuer: http://127.0.0.1:50110
network:
  allow_public_egress: false
```

切换到本机LiveKit集成时使用独立Profile覆盖，不修改业务代码：

```yaml
profile: dev-wsl-livekit-mock
runtime:
  execution: wsl-processes
  media_backend: livekit
  avatar_engine: test
features:
  recording: false
  multi_participant: true
  external_audio_ingress: false
livekit:
  ws_url: ws://127.0.0.1:7880
  server_api_url: http://127.0.0.1:7880
  server_config_file: .local/livekit/livekit.yaml
  api_key_file: .local/secrets/livekit-api-key
  api_secret_file: .local/secrets/livekit-api-secret
```

`test`引擎仅生成确定性测试帧并只允许在Mock Profile使用。Wav2Lip可在有GPU的研究Profile做快速闭环；没有单独商业授权时，生产Profile必须在配置校验阶段拒绝启用。

关闭 mTLS 仅限回环或隔离开发网络；认证中间件仍保留，可使用本地签发的测试身份。

开发机不默认把aiortc或LiveKit媒体进程放进Docker：Docker Desktop容器网络的UDP候选不等同于Windows浏览器可达地址。所选媒体进程在WSL中监听并由`make doctor-media`实际验证Windows浏览器连通性。完整命令、端口和Mock行为见[规格19](19-windows-wsl-dev.md)。

## 生产Profile

`deploy/helm`使用唯一版本化Helm Chart。若企业平台在M0通过ADR整体替换为Kustomize，则删除Helm模板，禁止两套来源并存。生产必须满足：

- Gateway、Scheduler、Session Directory、Orc至少2个副本。
- 模型服务副本数由容量报告决定，不使用固定“每种2个”的假高可用结论。
- Valkey/Redis采用高可用部署并验证故障语义；PostgreSQL和对象存储分别验证备份恢复与留存删除。
- Scheduler返回实例端点；Avatar按Session固定到Worker。
- Pod使用反亲和或拓扑分布，控制面副本不集中于同一节点。
- 模型Service Pod声明正确的GPU资源、节点选择和容忍配置。
- NetworkPolicy默认拒绝，只开放规范中的调用方向。
- 内部mTLS开启，证书轮换不需要重建镜像。
- TURN配置受认证保护，并同时提供UDP和必要的TCP/TLS兜底。
- 多人或录制Profile必须选择LiveKit；录制另行部署Egress和对象存储。
- 电话原媒体进入AI不是默认能力；确认后才部署External Audio Bridge，并使用Gateway一次性媒体许可。

LiveKit多副本必须按官方分布式模式共享其所需状态/消息基础设施，并让每个媒体节点的UDP地址对客户端或TURN真实可达。HTTP Gateway API只承载Gateway REST、gRPC和LiveKit WebSocket信令，不能代理WebRTC UDP。Egress独立部署和扩缩容；单个LiveKit媒体节点故障不承诺房间内媒体无感迁移，客户端与Avatar Worker必须按重连宽限重新加入或明确终止Session。

aiortc Profile不作为生产多人HA方案。它在Kubernetes测试多Worker时需要为绑定Worker提供可达的ICE候选或TURN relay；不能把Pod IP直接返回给Pod网段外浏览器并假设可达。

## 调用网络矩阵

| 来源 | 目标 | 允许流量 |
| --- | --- | --- |
| 浏览器 | Gateway | 443/TCP HTTPS |
| 浏览器 | Avatar Worker/TURN入口（aiortc） | WebRTC协商后的UDP；TURN TCP/TLS兜底 |
| 浏览器 | LiveKit | WebSocket信令 + WebRTC媒体 |
| 现有SIP Server | Gateway（可选） | gRPC/mTLS电话授权与关闭事件 |
| 现有SIP媒体层 | External Audio Bridge（可选） | 双向gRPC PCM Streaming或选定RTP范围 |
| LiveKit Egress | 对象存储/归档 | 内网存储协议 |
| Gateway | LiveKit Server API | 创建Room、签发受限短期Token和关闭Room |
| Avatar Worker | LiveKit | SDK信令、订阅目标音频轨和发布数字人音视频 |
| Avatar Worker | Orchestrator | 上行PCM、媒体事件、Drive/Interrupt控制流 |
| Avatar Worker | Voice Conversion Service | 双向gRPC PCM Convert流；Worker持有STREAM租约 |
| Gateway | Scheduler、Directory、Orc、Avatar Worker、PostgreSQL | 指定gRPC/数据库端口 |
| Orc | Scheduler、ASR、LLM、TTS、Avatar Worker、Directory | 指定gRPC端口 |
| Worker | Scheduler | gRPC/mTLS注册、容量心跳和draining状态 |
| Scheduler | Valkey/Redis | 原子容量预留、租约、实例状态和回收 |
| Worker | OTEL/日志出口 | 内网遥测端口 |
| 任意服务 | 公网 | 默认禁止 |

模型Worker之间不允许决定业务级联。首版ASR/LLM/TTS数据经Orc编排；只有压测证明PCM中转成为瓶颈后，才按规格02启用受Orc授权的Worker直连，调用顺序和取消权仍由Orc负责。

Envoy Gateway对SSE路由必须关闭响应缓冲，保持流式flush，并把空闲超时设为大于Session心跳周期；Gateway至少每15秒发送SSE注释心跳。入口不得缓存`text/event-stream`，也不得让通用HTTP重试复制已经开始的事件流。

## 健康与摘流

每个服务必须提供：

- `/livez`或标准gRPC health：事件循环/进程仍可工作。
- `/readyz`：依赖、模型、GPU和必要连接完成预热，可接受新请求。
- `/metrics`：Prometheus格式或统一Collector出口。
- `BeginDrain`管理动作：停止新租约，完成已有流。

模型Service readiness必须验证其拥有的Runtime已经真正加载并完成小型warm-up；不能只验证配置文件、sidecar进程或端口存在。建议探针：

| 服务 | Readiness关键条件 |
| --- | --- |
| ASR | 模型加载、一次短音频解码成功、容量未满 |
| LLM | 模型加载、最小生成成功、KV/显存余量满足阈值 |
| TTS | 目标音色加载、最短文本生成有效PCM |
| Voice Conversion | profile加载、短PCM流产生有效24 kHz输出、取消可回收上下文 |
| Avatar | 角色资产/模型/编码器就绪、可创建测试渲染上下文并上报真实动作能力 |

滚动升级：先标记draining，再等待活跃流归零；默认最大宽限120秒。超过上限必须记录被终止的会话数量。

## 资源与队列默认值

以下值用于项目初始配置，不代替模型容量测试：

| 项目 | 默认 |
| --- | ---: |
| Orc每实例最大Session | 100 |
| ASR输入缓冲 | 1秒音频 |
| LLM待调度队列 | 每实例最多2×并发槽 |
| TTS待调度队列 | 每实例最多2×并发槽 |
| Voice Conversion输入/输出缓冲 | 各≤200 ms音频；超过阈值背压或失败 |
| Avatar待发送视频 | 目标≤200 ms帧龄 |
| 控制事件队列 | 100，满时拒绝而非阻塞媒体线程 |
| 每Session每动作channel队列 | 16；低优先级满时明确拒绝或替换 |
| gRPC单消息上限 | 4 MiB |

实时音频按20 ms小块传输，不允许用单个大消息传整段WAV。

## 可观测性

必须使用OpenTelemetry或等价标准贯穿REST、gRPC和队列。指标至少包括：

- `session_active`、创建成功/失败、状态转换和终止原因。
- 各Worker `active_streams`、容量、排队、GPU利用率和显存。
- ASR final、LLM首token、TTS首音频、变声首包、Avatar首帧、动作确认/开始偏差和端到端首音延迟直方图。
- gRPC请求数、状态码、deadline、取消和重试。
- WebRTC RTT、jitter、丢包、NACK/PLI、码率、帧率和发送帧龄。
- 租约总数、续租失败、过期回收和draining时长。

告警最低集合：创建会话错误率、端到端P95超标、模型容量耗尽、Valkey/Redis不可用、租约续租失败、Avatar帧龄持续超标、TURN中继异常增长。

## 制品与私有化交付

- 镜像必须使用不可变digest，生成SBOM并完成漏洞扫描。
- Python/系统依赖、模型权重、角色资产和许可证清单必须随版本建立manifest。
- 生产部署不得在启动时从公网下载模型或代码。
- 支持离线导入镜像、模型和安装包，并用校验和验证完整性。
- 数据库/Redis key schema、protobuf和配置Schema必须有显式版本。

## Profile切换验收

从`mock`到`local-gpu-aiortc`再到`production`，允许改变配置、Secret、DNS、资源限制、副本数、可用Pipeline能力以及启动时唯一的MediaAdapter和AvatarEngine；不得修改Gateway、Orc业务流程或proto接口。`PipelineSpec`仍按Session选择已声明能力，但实现和媒体后端不能按Session选择。切换实现必须先摘流、结束已有Session并重启整套部署，不支持运行时热切换。具体测试见[规格 11：验证与验收](11-verification-plan.md)。
