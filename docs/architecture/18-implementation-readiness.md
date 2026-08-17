# 基线 18：全局架构审查与实施就绪清单

## 文档地位

本页是规格07–19的全局收敛结论，也是后续“根据文档从零生成项目”的首要入口。若旧页面中的示例与本页冲突，以本页和修订后的规格07–12、16–19为准；选型页面中的“候选”不能覆盖已经冻结的服务边界。

本次审查冻结的是架构职责、协议边界、状态语义和交付门禁，不冒充已经完成模型、硬件或容量验证。没有真实 GPU、模型权重、业务数据集和许可证证据时，项目只能完成 M0/M1，不能声明生产就绪。

## 审查后冻结的系统边界

```mermaid
flowchart LR
    Client["浏览器或业务客户端"]
    Entry["内网四层/七层入口"]
    Gateway["Gateway × N"]
    Directory["Session Directory × N"]
    Scheduler["Resource Scheduler × N"]
    Orc["Orchestrator × N"]
    ASR["ASR Service × N"]
    LLM["LLM Service × N"]
    TTS["TTS Service × N"]
    VC["Voice Conversion Service × N，可选"]
    Avatar["Avatar Media Worker × N"]
    LiveKit["LiveKit Server，可选"]
    Store["Valkey/Redis：实时目录和租约"]
    Meta["PostgreSQL：持久元数据，可选但生产录制必需"]
    Object["S3兼容对象存储：录制和角色资产"]

    Client -->|"HTTPS控制"| Entry --> Gateway
    Gateway --> Directory --> Store
    Gateway --> Scheduler
    Gateway -->|"按Session绑定"| Orc
    Gateway -->|"媒体Session控制"| Avatar
    Orc <-->|"双向gRPC流"| ASR
    Orc <-->|"gRPC流"| LLM
    Orc <-->|"gRPC流"| TTS
    Avatar <-->|"双向变声PCM"| VC
    Orc <-->|"TTS PCM、AvatarAction、事件和取消"| Avatar
    Client <-->|"aiortc Profile：WebRTC直连"| Avatar
    Client <-->|"LiveKit Profile：WebRTC"| LiveKit
    Avatar <-->|"LiveKit SDK参与者"| LiveKit
    Gateway -.->|"配置、审计和录制索引"| Meta
    LiveKit -.->|"Egress"| Object
```

### 唯一职责表

| 单元 | 唯一职责 | 明确禁止 |
| --- | --- | --- |
| Gateway | 身份、租户授权、配额、Session API、SDP或Room凭据、幂等入口 | 转发持续PCM/RTP、加载模型、保存唯一热状态 |
| Orchestrator | Session生命周期；按Pipeline管理Turn/generation、内存对话历史、模型调用、分句、Action Planner、取消、SSE源事件和Trace | 接收原声/变声直驱PCM、推理、持久化完整对话、视频编码、WebRTC拥塞控制 |
| Resource Scheduler | 容量注册、分配、租约、draining和实例隔离 | 转发模型输出或媒体数据 |
| Session Directory | Session公开状态、稳定Binding和CAS | 保存原始媒体、对话全文或模型缓存 |
| ASR Service | 项目gRPC契约到自托管ASR Runtime的适配 | 调LLM或决定业务流程 |
| LLM Service | 项目gRPC契约到自托管LLM Runtime的适配 | 持有唯一对话历史、调TTS |
| TTS Service | 项目gRPC契约到自托管TTS Runtime的适配 | 调Avatar或决定播放顺序 |
| Voice Conversion Service | 双向流式音色转换、连续timebase和取消；不拥有浏览器媒体Session | 调Orc/Avatar引擎、决定业务降级或把失败静默改为原声 |
| Avatar Media Worker | 选定数字人引擎、唯一音频驱动源、音频特征、动作仲裁、推理、编码、媒体适配器和会话时钟 | 把原始视频帧跨服务搬运、让Orc中转直驱PCM、选择下一个业务模型 |
| LiveKit | 多人房间、SFU、WebRTC媒体路由；Egress按需录制 | 业务鉴权、模型选择、对话状态机 |

## 已删除的重复部署单元

以下职责不再作为三套独立服务同时存在：

```text
avatar_service/
aiortc_media/
livekit_agent/
```

它们合并为一个 `avatar_worker/`：

```text
avatar_worker
├── AvatarEngine：真实环境为wav2lip或ditto；Mock/CI为test；启动时只实例化一个
└── MediaAdapter：aiortc或livekit，启动时只实例化一个
```

这样原始帧、Tensor、编码器和音视频时钟留在同一进程，避免为了形式上的微服务拆分增加帧复制、网络带宽、排队和故障点。LiveKit Profile中，Avatar Worker自己作为房间参与者订阅目标用户音频并发布数字人音视频，不再额外启动一个与它职责重叠的AI Media Agent。

`MediaAdapter`是Worker内部Python接口，不是独立gRPC服务，所以首版不生成`media.proto`。Gateway只调用`AvatarWorkerService`的会话控制接口；持续媒体不经过Gateway。

首版不包含离线Avatar角色生成Worker和离线任务队列：实时链路只消费预生成角色资产；引入离线生成时必须另立ADR并做GPU容量隔离。

## 资源选择不是一次性占住全部GPU

原设计在创建Session时同时租住ASR、LLM、TTS和Avatar，会让大量只在线但没有讲话的Session占住模型容量。修订后使用三种分配范围：

| 范围 | 资源 | 默认持续时间 |
| --- | --- | --- |
| `SESSION` | Orchestrator、Avatar Worker | 整个媒体Session |
| `STREAM` | ASR、Voice Conversion | AI语音使用ASR；变声由Avatar Worker持有Voice Conversion流；断流后释放 |
| `TASK` | LLM、TTS | 按Pipeline的一次generation或synthesis，结束即释放 |

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant G as Gateway
    participant S as Scheduler
    participant O as Orchestrator
    participant A as ASR
    participant L as LLM
    participant T as TTS
    participant C as Voice Conversion
    participant V as Avatar Worker

    B->>G: 创建Session（PipelineSpec）
    G->>S: Acquire SESSION(Orchestrator, Avatar)
    S-->>G: session_lease + 两个稳定Binding
    G->>V: CreateAvatarSession(PipelineSpec)
    V-->>G: avatar_session_id + capabilities + READY
    G->>O: StartSession（PipelineSpec + Avatar Binding）
    O-->>G: StartSessionResponse
    G-->>B: session_id + PipelineSpec + media descriptor
    alt 原声直驱
        B->>V: 浏览器WebRTC上行音频
        V->>V: 解码、重采样、提取特征并驱动渲染
        V-->>B: 原声音频 + 数字人视频
    else 变声驱动
        B->>V: 浏览器WebRTC上行音频
        V->>S: Acquire STREAM(VOICE_CONVERSION)
        S-->>V: voice_stream_lease + endpoint
        V->>C: Convert双向PCM流
        C-->>V: 24 kHz变声PCM
        V->>V: 同一PCM驱动口型/音频动作
        V-->>B: 变声音频 + 数字人视频
    else AI语音对话
        B->>V: 浏览器WebRTC上行音频
        V->>O: 16 kHz PCM
        O->>S: Acquire STREAM(ASR)
        S-->>O: asr_stream_lease + endpoint
        O->>A: Recognize双向流
        A-->>O: ASR final
        O->>S: Acquire TASK(LLM)
        S-->>O: llm_task_lease + endpoint
        O->>L: Generate
        L-->>O: token流
        O->>S: Acquire TASK(TTS)
        S-->>O: tts_task_lease + endpoint
        O->>T: Synthesize
        T-->>O: PCM流
        O->>V: Drive(PCM, generation)
        V-->>O: 播放/完成状态
        O-->>G: Turn状态事件
        G-->>B: SSE Turn状态
        V-->>B: TTS音频 + 数字人视频
    else 文本播报或AI文本对话
        B->>G: TEXT_INPUT
        G-->>B: 202 Accepted
        G->>O: 文本事件
        opt LLM_CHAT
            O->>S: Acquire TASK(LLM)
            S-->>O: llm_task_lease + endpoint
            O->>L: Generate
            L-->>O: token流
        end
        O->>S: Acquire TASK(TTS)
        S-->>O: tts_task_lease + endpoint
        O->>T: Synthesize
        T-->>O: PCM流
        O->>V: Drive(PCM) + 文本语义AvatarAction
        V-->>O: action accepted/completed
        O-->>G: Turn/动作状态事件
        G-->>B: SSE状态
        V-->>B: TTS音频 + 数字人视频
    end
    opt 任意Pipeline上的接口动作
        B->>G: AVATAR_ACTION
        G-->>B: 202 Accepted
        G->>O: 鉴权和幂等后的动作
        O->>V: AvatarAction
        V-->>O: accepted/rejected/completed
        O-->>G: 动作事件
        G-->>B: SSE动作状态
    end
```

上图省略媒体后端分支：LiveKit Profile必须在`CreateAvatarSession`前由Gateway创建Room并生成独立的浏览器/Avatar Participant Token，再把`livekit_join`随内部请求交给绑定Worker；aiortc Profile不执行该步骤。两条路径都先创建Avatar Session、获得`avatar_session_id`，再启动Orc，避免Orc向尚不存在的媒体Session发送PCM。

`PipelineSpec`与媒体Profile正交并在Session创建后不可变。所有组合都持有SESSION Scope的Orc和Avatar绑定，只申请图中所需的最小短租约；原声/变声直驱的Orc只拥有生命周期、动作控制和公开Session状态，不接收浏览器PCM。`MotionMode`控制自动动作来源，显式接口动作在任意组合都经过能力校验。

开发Static Scheduler仍返回固定端点；生产Dynamic Scheduler根据模型、容量、显存、队列和draining状态选择实例。调用接口和Scope语义不变。

ASR负责已建立流内的VAD/端点检测并输出语音边界；普通静音不释放STREAM。Scheduler创建SESSION租约时直接把选中的Orc记为唯一Owner，Gateway只申请和失败清理、不续租；ASR/LLM/TTS租约由调用Orc持有，Voice Conversion STREAM由持流Avatar Worker持有。浏览器业务事件统一由Gateway SSE输出，不能因aiortc/LiveKit不同而分叉。

## 两类媒体路径与三个启动Profile

### aiortc轻量开发Profile

```text
浏览器 WebRTC
  ↕
Avatar Media Worker(aiortc + 选定AvatarEngine)
  ↕ PCM/事件
Orchestrator ↔ ASR / LLM / TTS；Avatar Worker ↔ Voice Conversion
```

适合一对一开发、Mock闭环和低依赖调试。Worker持有PeerConnection，Gateway只代理SDP控制；不支持多人和服务器端房间录制。

### LiveKit房间Profile

```text
浏览器 WebRTC ↔ LiveKit Room ↔ Avatar Media Worker(LiveKit SDK + 选定AvatarEngine)
                                      ↕ PCM/事件
                               Orchestrator ↔ ASR / LLM / TTS
                               Avatar Worker ↔ Voice Conversion
LiveKit Room → Egress → S3兼容对象存储（启用录制时）
```

LiveKit负责弱网媒体路由和多人房间，Avatar Worker仍是AI媒体所有者。Gateway创建业务Session、签发短期Participant Token并实施租户授权；不能把“能加入Room”当成业务权限已经自动成立。

同一条LiveKit数据路径有两个部署级别：无GPU的`dev-wsl-livekit-mock`只启动本机LiveKit Server和Test Avatar，用于验证Room、Token、controller/viewer及Participant轨道；生产`prod-livekit`再加入真实Avatar、TLS、TURN、持久状态，并在录制启用时单独部署Egress。LiveKit不是“只能在生产使用”，但本机开发成功也不能代替生产网络、安全、容量和录制验收。

两种MediaAdapter都装在Avatar Worker边界内，但媒体实现只由启动Profile在部署组合根装配。Worker业务核心只接收统一接口：aiortc实现持有PeerConnection；LiveKit实现内置客户端SDK并作为Participant加入Room。业务代码中不使用`if media_backend == ...`分叉Session流程，未选实现及其基础设施不启动。

首版多人房间采用单controller模型：一名经Gateway授权的参与者按Pipeline驱动原声、变声或ASR，其他viewer只观看/收听；文本Pipeline不订阅上行轨。Avatar Worker不得订阅全房间混音。真正的多人同时对话需要每人独立识别/变声流、说话权仲裁、字幕归属和隐私策略，必须另立ADR后再加入范围。

## 现有SIP系统与外部音频桥是可选扩展

如果SIP客户端或业务前端直接通过普通WebRTC加入XAvatar，而SIP电话音频本身不进入AI流水线，则不需要任何Telephony Bridge。

只有满足下面条件时才部署`external_audio_bridge`扩展：

```text
电话中的上行声音必须进入ASR
并且TTS返回音频必须回到原电话媒体
```

该扩展通过现有SIP媒体层提供的非SIP双向PCM或RTP接入LiveKit Room。它不是核心服务、不处理REGISTER/INVITE，也不在默认`prod-livekit` Profile中启动。规格17只在该能力被业务确认并完成接口PoC后成为发布门禁。

## 状态、业务数据和媒体数据必须分层

| 数据 | 存储 | 原因 |
| --- | --- | --- |
| Session路由、Binding、租约、幂等键 | Valkey/Redis | 低延迟、TTL和CAS；允许按故障策略重建 |
| 租户配置、角色/音色目录、审计索引、录制索引 | PostgreSQL或现有企业关系库 | 需要事务、迁移、备份和可追溯性 |
| 录制、角色素材、离线生成物 | 内网S3兼容对象存储 | 大对象生命周期、加密、留存和删除策略 |
| 原始实时PCM、视频帧 | 不落状态库 | 只在有界内存队列中流动 |

Session Directory是实时协调目录，不承担零数据丢失的业务数据库承诺。若Redis/Valkey故障导致Binding不可恢复，首版允许明确终止受影响会话并重建；录制索引和审计记录不能只存在Redis中。

## 开发到生产不改业务代码的边界

必须保持不变：

- OpenAPI/protobuf字段、错误码、Session/Turn/generation状态机。
- 组合式`PipelineSpec`、Voice Conversion和`AvatarAction`的不可变/状态/仲裁语义。
- Scheduler的`SESSION/STREAM/TASK`分配语义。
- AvatarEngine和MediaAdapter接口。
- 配置Schema、健康检查、结构化日志和Trace字段。
- Mock和真实模型共用的契约测试。

允许通过部署和配置改变：

- 副本数、DNS、证书、Secret、GPU资源和节点选择。
- Static/Dynamic Scheduler实现。
- 单实例与HA Valkey/Redis。
- `aiortc | livekit`、真实模型`wav2lip | ditto`启动选择；`test`只允许Mock/CI。
- 是否启动Egress、对象存储、外部音频桥和完整观测后端。

不承诺同一镜像覆盖所有模型Runtime。控制面可以统一Python版本；FunASR、vLLM/SGLang、CosyVoice和Ditto必须使用各自验证过的Python/CUDA/驱动镜像和锁文件。开发与生产复用的是同一服务版本和同一硬件家族镜像，不是用一个万能镜像兼容NVIDIA与所有国产卡。

## 从零到生产仍需补齐的输入

### M0开始前必须确认

- 新仓库名称、代码托管和CI平台。仓库名已确认为`xavatar-next`，落地方式为新建独立仓库（TEST-ARC-001）；代码托管与CI平台仍待确认。
- 控制面语言基线；默认FastAPI + Python 3.12 + gRPC AsyncIO。
- 首个默认开发Profile：冻结为Windows + WSL2 + Docker Desktop上的`dev-wsl-mock`，即`aiortc + test`，不需要GPU或真实模型；同环境必须另提供互斥的`dev-wsl-livekit-mock`验证房间集成。
- 是否把“电话原媒体进入AI”列入首版；默认否。

### M2真实模型前必须确认

- GPU厂商、准确型号、显存、单机卡数、驱动和容器运行时。
- ASR/LLM/TTS/Voice Conversion/Avatar具体代码、权重、版本、校验和与许可证。
- 真实业务ASR语料、LLM对话集、TTS文本/音色和Avatar角色资产。
- Ditto动作事件最小集合及不支持时的错误语义。
- 目标变声音色、Voice Conversion profile和音色/模型授权。

### M3生产前必须确认

- 峰值在线、同时讲话/生成、房间人数、会话时长和增长预估。
- 企业OIDC、租户/角色模型、管理员权限和服务身份体系。
- 域名、证书、NetworkPolicy、TURN可达范围和内网DNS。
- 录制类型、主记录来源、对象存储、加密、留存、删除和法律用途。
- PostgreSQL/Valkey备份、RPO/RTO、恢复责任人和演练频率。
- 离线镜像仓库、模型制品库、SBOM、签名和漏洞处置流程。

缺少以上任一生产输入时，生成器必须把对应ADR标记为`BLOCKED`，不能填一个看似合理的默认值后声称生产规格已经冻结。

## 生产工程仍必须生成的交付物

后续从本规格生成项目时，除了业务代码，还必须产出：

1. OpenAPI、protobuf、错误目录、配置JSON Schema和生成代码锁定基线。
2. 数据库迁移、Redis key规范、对象存储路径/生命周期规范。
3. WSL开发进程监督器、Compose基础设施Profile与Helm Chart；不同时维护Kustomize第二套模板。
4. NetworkPolicy、Pod Security、非root容器、readiness/liveness/startupProbe、PDB和draining。
5. 模型/硬件/数据集/许可证manifest以及离线导入、校验和回滚工具。
6. 单元、契约、Mock E2E、真实模型、性能、弱网、故障、安全、升级和恢复测试。
7. SLO仪表盘、告警规则、日志字段、Trace采样和敏感字段脱敏规则。
8. 容量报告、GPU放置表、扩容公式和过载时的快速拒绝策略。
9. 威胁模型、权限矩阵、Secret/证书轮换、依赖漏洞和渗透测试报告。
10. 安装、升级、摘流、回滚、备份恢复、证书过期、GPU故障和录制失败Runbook。
11. `Requirement → Contract → Code → Test → Evidence`机器可检查追踪表。
12. 生产候选发布报告和正式风险接受记录。

## 最终实施门禁

只有以下条件同时成立，才允许进入生产：

- 所有MUST需求都有自动化测试和可定位证据。
- 真实模型在目标硬件上完成质量、首包、并发、取消和长稳测试。
- 生产Profile没有加载未选模型、未选媒体后端或开发Mock。
- 多副本下Session、ASR流和Avatar Worker不会漂移到错误实例。
- 打断后旧generation不能再次播放，所有实时队列有界。
- 变声使用同一输出PCM驱动口型和发布音频，失败不静默回退原声。
- API、文本、音频和空闲动作经过能力协商、幂等终态和确定性channel仲裁。
- 弱网、TURN兜底、ICE重建和媒体降级通过验收。
- 备份恢复、滚动升级、摘流和回滚经过真实演练。
- 模型权重、角色素材、音色、代码和镜像许可证均经审批。
- 离线环境能够从空白节点完成安装和验收，运行期间无公网依赖。

执行顺序以[规格 12：新项目生成蓝图](12-generation-blueprint.md)为准；尚未冻结的模型和平台输入以[决策表 15](15-decision-register.md)为准。
