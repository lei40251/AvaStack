# 选型 13：模型、Gateway 与实时媒体

## 本页结论

截至 2026-08-13，本页给出的不是“永远最好的产品榜单”，而是适合 AvaStack 私有化、中文实时对话、流式输出和多 GPU Worker 的首轮候选。正式冻结前必须在目标硬件和业务语料上跑同一套测试。

第一轮建议如下：

| 领域 | 当前项目 | 首选建议 | 对照候选 | 当前状态 |
| --- | --- | --- | --- | --- |
| Gateway | aiohttp 应用同时承载业务和 WebRTC | 全新FastAPI控制面 | 不继承现有Gateway代码 | 已确认全新实现 |
| ASR | FunASR 2-pass，外部 WSS | 保留 FunASR 生态；先用成熟 Paraformer 2-pass | Fun-ASR-Nano 实时服务 | 需要业务音频 A/B |
| LLM | DashScope `qwen-plus` 公网 API | 4090先测Qwen3.5-9B；27B量化作挑战者 | vLLM与SGLang对照 | 需要目标GPU验证 |
| TTS | CosyVoice HTTP 适配器，具体权重未锁定 | Fun-CosyVoice3-0.5B | Qwen3-TTS | 需要音色、首包和许可证验证 |
| 流式变声 | 无 | 单独Voice Conversion Service，模型待同硬件PoC冻结 | 原声回环只允许Mock验证，不是生产降级 | 需要音色、实时率、授权和长稳验证 |
| 数字人 | Wav2Lip、MuseTalk、Ultralight 可选 | 无GPU开发用Test Engine；GPU研究可选Wav2Lip；生产候选Ditto | MuseTalk作为第三候选 | 单引擎启动已确认 |
| WebRTC | Avatar 进程内 aiortc | 启动时选择aiortc或LiveKit，单次部署只选一个 | SRS仅用于直播/协议转换 | 单后端启动已确认 |
| 麦克风上行 | 浏览器直接连 Avatar 进程 | 由启动Profile固定为aiortc直达或LiveKit Adapter订阅 | 不按Session切换 | 已确认 |

“首选”只表示当前约束下的默认起点。没有目标 GPU、并发数、角色形态和业务音频集时，不能负责任地冻结具体权重、量化精度和单卡并发。

## 当前项目到底用了什么

当前源码证据如下：

- `app.py` 固定 `CUDA_VISIBLE_DEVICES=0`，启动时加载一个数字人模型和默认角色，`max_session` 默认为 2。
- `conf.yaml` 选择 `funasr`、`mode: 2pass`，但地址是外部 `wss://.../asr`；这不是完整的本地 ASR 部署。
- `llm.py` 使用 OpenAI 兼容客户端访问 DashScope，模型是 `qwen-plus`；这不满足“内网断网可运行”。
- `conf.yaml` 选择 `cosyvoice`，通过 `http://127.0.0.1:8082/tts` 调用；项目只实现适配器，没有冻结实际模型权重和服务版本。
- `app.py` 支持 `musetalk`、`wav2lip`、`ultralight`；模型和 WebRTC PeerConnection 都在 Avatar 进程内。
- `server/rtcrecv.py` 从 aiortc 收到浏览器音频，重采样成 16 kHz、单声道、20 ms PCM，再交给 ASR 适配器。
- `server/rtc_manager.py` 配置了本机 TURN 地址和静态 `test/test` 凭据，但仓库没有可证明已部署的 TURN 服务。

因此，现状更准确的描述是“单体数字人媒体服务 + 外部或本机模型适配器”，而不是已经拆好的四类私有模型微服务。下一代项目不会迁移或复用这些实现；以下事实只用于识别需求、风险和测试样例。

## Gateway：aiohttp 与 FastAPI

当前 aiohttp 并没有选错。它原生支持异步 HTTP、WebSocket、中间件和生命周期信号，且 aiortc 示例生态与它结合自然。[aiohttp 官方文档](https://docs.aiohttp.org/en/stable/index.html)

新 Gateway 的主要职责是鉴权、REST/OpenAPI、参数校验、Session创建、一次性电话许可和控制事件，而不是处理RTP。FastAPI在OpenAPI、JSON Schema、类型校验、依赖注入、OAuth2/JWT集成方面更适合从零实现控制面。[FastAPI 官方特性](https://fastapi.tiangolo.com/features/)

建议边界：

```mermaid
flowchart LR
    Browser["浏览器"] -->|"HTTPS / SDP / 控制事件"| Gateway["FastAPI Gateway"]
    Gateway -->|"gRPC 控制"| Orc["Orchestrator"]
    Gateway -->|"分配与绑定"| Scheduler["Scheduler / Directory"]
    Browser <-->|"WebRTC 音视频"| Avatar["Avatar Media Worker：aiortc或LiveKit适配器"]
```

新项目不保留旧aiohttp Gateway。aiortc Profile由Avatar Media Worker内部适配器承载，不和Gateway共享进程或生命周期，也不再另建一个只负责搬运原始帧的媒体服务。

## ASR：保留 FunASR，但重新冻结模型与服务

### 当前方案的优势

FunASR 本身覆盖流式/非流式 ASR、VAD、标点和说话人等能力；当前 2-pass 路径也与“先出流式结果、句末再修正”的实时对话目标匹配。[FunASR 官方仓库](https://github.com/modelscope/FunASR)

新项目不复用当前FunASR适配器，但FunASR的2-pass能力与“先出流式结果、句末修正”的实时目标吻合，因此仍可作为从零实现ASR Service时的基线候选。选择依据必须是业务语料、延迟、许可证和目标GPU实测，不是旧代码兼容性。

### ASR 候选对比

| 候选 | 适合点 | 风险/代价 | 本项目建议 |
| --- | --- | --- | --- |
| FunASR Paraformer 2-pass | 流式链路成熟；VAD/标点/热词完整 | 需要全新实现统一gRPC Worker；流式准确率要用行业语料验证 | M2 基线 |
| Fun-ASR-Nano 实时服务 | 新一代模型能力；官方生态继续维护 | 新运行时、显存和实时首包仍需压测；不能只看离线 WER | 挑战者 A/B |
| WeNet | 强调 production-first；流式和 C++ 部署成熟 | 新生态的训练和运维成本更高 | FunASR 不达标时再进入决赛 |

WeNet 是值得保留的第二生态候选，但在没有证明 FunASR 达不到业务指标前，不建议仅为“架构更纯”而切换。[WeNet 官方仓库](https://github.com/wenet-e2e/wenet)

### ASR 冻结门槛

- 使用真实业务噪声、口音、专有名词、打断和 30 分钟长连接音频集。
- 同时记录 partial 首包、final 延迟、CER、热词命中、显存、单卡并发和流中断恢复。
- Orc 只消费统一的 `AsrEvent`；底层是 WebSocket、gRPC 或模型原生接口不得泄露到编排逻辑。
- 首期建议使用 FunASR Paraformer 2-pass；只有 Fun-ASR-Nano 在相同硬件上明显改善准确率且不破坏时延预算，才替换基线。

## LLM：全新本地开放权重服务

### 当前方案的优势和硬阻断

旧项目通过公网`qwen-plus`说明流式token是有效需求，但新项目不复用该客户端。LLM Service从零实现内部gRPC契约，并连接同Pod的完全私有化Runtime；公网DashScope不进入任何运行Profile。

### 模型候选

GPU大概率接近RTX 4090时，首个可执行基线调整为 `Qwen3.5-9B`，再用量化的 `Qwen3.5-27B` 做质量挑战者。4090官方规格是24 GB GDDR6X且没有NVLink；在同卡还要运行TTS或数字人时，直接把27B当无条件默认会挤压KV Cache和并发空间。[RTX 4090官方规格](https://www.nvidia.com/en-us/geforce/graphics-cards/40-series/rtx-4090/)

Qwen3.5-9B与27B官方模型卡均标注Apache-2.0并支持本地推理生态。[Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B)、[Qwen3.5-27B](https://huggingface.co/Qwen/Qwen3.5-27B)

第二候选不先冻结另一个品牌的大模型，而是同系列的稀疏或更大规格，例如 `Qwen3.5-35B-A3B` 或 `122B-A10B`。原因是当前还不知道 GPU 型号、单机卡数、并发和最大上下文；先写死更大模型只会制造不可执行的规格。

如果 Qwen 在内部对话集上不达标，再引入 GLM/DeepSeek 同级开放模型做第二轮。大模型公开榜单不等于实时语音场景排名：语音对话更关心首 token、短回答服从、中文口语、可打断和显存，而不是长思考或代码榜单。

### 推理服务候选

| 候选 | 优势 | 代价 | 建议 |
| --- | --- | --- | --- |
| vLLM | OpenAI 兼容接口、流式输出、成熟的并发和监控生态 | 新模型支持节奏需要验证；参数较多 | 默认基线 |
| SGLang | 高吞吐、前缀缓存和复杂并行能力强；Qwen 官方模型卡给出启动方法 | 团队运维经验通常少于 vLLM | 同模型压测挑战者 |

vLLM和SGLang作为独立Runtime容器，与LLM Service适配层部署在同Pod/同GPU服务器并通过localhost调用。Orc只调用项目自己的`LlmService.Generate`（规格08冻结的方法名）。Runtime端口不在集群内暴露，服务副本和Runtime一一对应。

### LLM 冻结门槛

- 目标硬件上测试 BF16/FP8/INT4 的质量差和并发，不用理论显存推断代替实测。
- 语音模式默认短回答，并优先使用非思考/低思考配置；长思考会直接增加首音延迟。
- 验证首 token P50/P95、token/s、并发排队、取消后资源释放、中文口语质量和敏感数据不出网。
- 4090级24 GB卡的首轮建议是 `Qwen3.5-9B + vLLM`；27B量化版必须与数字人分卡后再测。国产卡不得依据“支持CUDA”口头描述直接复用镜像，必须拿到具体型号、驱动、PyTorch扩展、推理引擎和算子兼容矩阵。

## TTS：CosyVoice 与 Qwen3-TTS

新项目从零实现TTS Service的gRPC Streaming契约。CosyVoice因流式能力、模型规模和中文生态成为基线候选；首版在TTS Service进程内使用冻结版本的Python流式推理接口，不虚构一个固定的官方gRPC Runtime，也不复用旧HTTP适配器。

| 候选 | 优势 | 风险/代价 | 本项目建议 |
| --- | --- | --- | --- |
| Fun-CosyVoice3-0.5B | 官方提供流式和服务部署路径；模型较小 | 必须核对具体音色资产、前处理依赖和中文行业文本效果 | 首选 |
| Qwen3-TTS | 官方强调流式、声音设计、克隆和表现力 | 更新、资源消耗和长连接稳定性需要单独验证 | 挑战者 |

官方仓库分别见 [CosyVoice](https://github.com/QwenAudio/CosyVoice) 和 [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)。

不要根据一段展示音频决定 TTS。需要同一音色、同一文本、同一 GPU 对比：首 PCM、实时率、数字/英文/符号读法、长文本断句、情绪一致性、克隆授权和连续运行显存增长。

首轮建议`Fun-CosyVoice3-0.5B`，因为模型规模和实时目标更匹配；如果Qwen3-TTS在目标音色上明显更自然且首包达标，再切换。Fish Speech、IndexTTS等候选只有在法务确认模型、代码、权重和训练数据条款后才进入商业基线。

## 流式变声：独立能力，不伪装成TTS

变声驱动的输入和输出都是连续音频，具有每流状态、低延迟、背压和取消需求，不能用TTS的“文本→分句音频”接口承载，也不能让Orc中转每个PCM块。首版定义独立`VoiceConversionService.Convert`双向流：绑定Avatar Worker发送16 kHz PCM、接收24 kHz PCM，并用同一输出同时生成口型/音频动作和发布下行声音。

具体变声模型暂不在没有业务音色、目标GPU和许可证证据时拍板。模型决赛至少比较：目标音色相似度/自然度、首包与实时率、长连接漂移、噪声和非语音保真、取消回收、单卡并发、权重/音色授权。任一失败都必须产生明确错误；“把输入原样返回”只允许作为Mock场景，生产不能用它静默降级。

## 数字人：Wav2Lip 与 Ditto 单引擎启动

### 当前方案判断

当前默认能力包含 Wav2Lip，但其官方仓库明确把开源版本限定为个人、研究和非商业用途，所以不能作为私有化商业交付的默认模型。[Wav2Lip 官方说明](https://github.com/Rudrabha/Wav2Lip)

Wav2Lip可用于有GPU的研究Profile，但只提供口型同步，不满足可控头部、表情和动作的核心需求；普通Windows无GPU开发Profile使用不加载权重的Test Engine。Ditto官方定位是可控实时Talking Head，因此作为实时通话生产Profile候选。[Ditto 官方仓库](https://github.com/antgroup/ditto-talkinghead)

### 数字人候选对比

| 候选 | 角色形态 | 优势 | 风险/代价 | 建议 |
| --- | --- | --- | --- | --- |
| Test Engine | 测试图案和同步标记 | 无GPU、确定性、可注入故障 | 不代表真实画质与性能 | Mock/CI Profile |
| Wav2Lip 开源版 | 口型同步 | GPU研究闭环较简单 | 不支持完整可控动作；明确非商业 | 研究Profile |
| Ditto | 可控实时 Talking Head | 满足动作、表情方向 | 新适配器、角色资产和GPU容量需实测 | 动作场景生产候选 |
| MuseTalk 1.5 | 固定角色实时口型 | 实时路径清晰 | 不进入首版实现 | Ditto不达标时重新决策 |

Ditto 官方项目定位为可控的实时 Talking Head，适合作为第二条验证线。[Ditto 官方仓库](https://github.com/antgroup/ditto-talkinghead)

Test Engine、Wav2Lip和Ditto实现统一`AvatarEngine`接口。Mock/CI只能注入`test`，真实模型Profile只能注入`wav2lip | ditto`之一，Session请求没有引擎选择字段。引擎必须上报真实`lip_sync/gesture/expression/gaze/posture/audio_reactive/text_semantic`能力；Wav2Lip收到不支持动作应明确拒绝，Ditto也只能接受冻结白名单。Wav2Lip未取得商业授权前，生产Profile启动即拒绝。首版实时渲染只使用预生成角色资产，离线角色生成链路不在首版范围（见规格07首版不包含清单）。

声音或文本自动适配动作不新增第二个Avatar控制协议：音频反应在Worker内从最终播放PCM/韵律生成；文本语义由Orc的受限Action Planner映射；外部接口控制由Gateway鉴权。三者和空闲动作统一为`AvatarAction`，由Worker按channel与固定优先级仲裁，口型保持独立。

## WebRTC：何时保留 aiortc，何时引入媒体服务器

### 方案 A：Avatar Worker 内 aiortc

适合一名浏览器用户与一个数字人会话一对一连接。它少一次媒体转发、便于把生成帧直接塞入 Track，也和当前代码最接近。aiortc 提供 Python 中的 ICE、DTLS、SRTP、RTP/RTCP 和媒体 Track 控制。[aiortc 官方文档](https://aiortc.readthedocs.io/)

代价是 PeerConnection 成为 Avatar Worker 的有状态资源：Scheduler 必须把 `session_id` 绑定到同一个 Worker，重连期内不能随意负载到另一副本。另外aiortc是发布节奏较慢的单维护者项目：生成时必须锁定经过验证的aiortc/PyAV版本，并在bootstrap中验证所选Python 3.12的轮子可用性。

### 方案 B：LiveKit 自托管

适合多人房间、录制、多个消费者订阅、统一 TURN 和独立扩展媒体层。LiveKit Server本身不依赖GPU，可以在普通笔记本上搭配Test Avatar做Room集成开发；录制仍需要单独的Egress服务，生产还需要TLS、TURN、可达媒体端口和分布式状态。LiveKit Adapter内置客户端SDK，让Avatar Worker作为受限Participant加入Room，不是在Worker里再运行一套LiveKit Server。[LiveKit 自托管文档](https://docs.livekit.io/transport/self-hosting/)

### SRS 的位置

SRS 更适合 WHIP/WHEP、直播分发、RTMP/WebRTC 协议转换和一对多媒体场景，而不是替代数字人渲染 Worker。[SRS WebRTC 文档](https://ossrs.io/lts/en-us/docs/v7/doc/webrtc)

当前需求包含录制并可能需要多人，所以生产Profile使用LiveKit；无GPU开发默认使用依赖较少的aiortc，也提供`livekit + test`独立Profile提前验证Room、Token、角色和轨道。两者实现Avatar Worker内部同一`MediaAdapter`契约，由部署组合根按Profile注入且单次部署只启动一个，不按Session选择，业务代码不写媒体后端条件分支。电话原媒体是否进入AI尚未确认，不作为LiveKit Profile自动包含的能力。切换Profile需要摘流并重启。

## 麦克风上行路径

首期建议保留当前方向，但把控制面和数据面分开：

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant G as Gateway
    participant A as Avatar Worker / aiortc
    participant O as Orc
    participant S as ASR Worker
    participant V as Voice Conversion

    B->>G: 创建会话（PipelineSpec）
    G->>A: 创建已绑定Avatar Session（PipelineSpec）
    A-->>G: avatar_session_id + capabilities + READY
    G->>O: StartSession（PipelineSpec + AvatarBinding）
    O-->>G: StartSessionResponse
    G-->>B: session_id + media descriptor + capabilities
    B->>G: 提交SDP Offer
    G->>A: 路由 SDP 到已绑定 Worker
    A-->>G: SDP Answer
    G-->>B: SDP Answer
    B<<->>A: WebRTC 音视频
    alt 原声直驱
        B->>A: 浏览器上行音频
        A->>A: 解码、重采样、提取特征并驱动渲染
        A-->>B: 原声音频 + 数字人视频
    else 变声驱动
        B->>A: 浏览器上行音频
        A->>V: Convert双向PCM流
        V-->>A: 24 kHz变声PCM
        A->>A: 同一PCM生成口型/音频动作
        A-->>B: 变声音频 + 数字人视频
    else AI语音对话
        B->>A: 浏览器上行音频
        A->>O: 16 kHz mono PCM 流
        O->>S: 已绑定ASR流
        S-->>O: partial / final 文本事件
        O->>A: 打断、generation、播放控制
        A-->>O: 播放/打断状态
    else 文本播报或AI文本对话
        B->>G: TEXT_INPUT
        G-->>B: 202 Accepted
        G->>O: 文本事件
        O->>A: TTS PCM + 文本语义AvatarAction
        A-->>O: 动作状态
        O-->>G: Turn/动作事件
        G-->>B: SSE状态
    end
    opt 任意Pipeline上的接口动作
        B->>G: AVATAR_ACTION
        G-->>B: 202 Accepted
        G->>O: 鉴权后的动作事件
        O->>A: AvatarAction
        A-->>O: accepted/rejected/completed
        O-->>G: 动作状态事件
        G-->>B: SSE动作状态
    end
```

关键规则：

- Gateway 只处理信令和控制，不转发 RTP、视频帧或持续 PCM。
- 首版PCM经过Orc以简化取消、追踪和错误处理；只有压测证明成为瓶颈后，才按绑定和mTLS让Avatar Worker直传ASR，Orc仍拥有控制权。
- ASR、LLM、TTS、Avatar 之间仍不直接决定下一步；它们只收任务、产出流，由 Orc 控制业务状态。
- 采用LiveKit时，同一个Avatar Worker使用LiveKitAdapter订阅目标用户麦克风并发布合成音视频；外部API和Orc状态机不变。
- `PipelineSpec`是创建Session时选择且不可变的业务组合，不是媒体后端：原声留在Worker，变声由Worker直连Voice Conversion，文本从Gateway进入Orc，只有AI语音对话执行完整ASR/LLM/TTS链。所有合法组合都能运行在aiortc或LiveKit Profile上；动作策略与音频来源正交，但仍受所选Avatar能力限制。

## 可选电话入口：只有原电话媒体进入AI时才桥接

你已有参考JsSIP的标准SIP客户端和SIP Server。若SIP客户端或业务前端另外通过普通WebRTC进入AvaStack，而电话音频本身不进入ASR/TTS，项目完全不需要电话媒体桥。

只有电话上行必须进入ASR、TTS必须返回原电话时，才启用可选External Audio Bridge。首版仍不引入LiveKit SIP：现有系统负责全部SIP信令与电话媒体，再通过双向PCM Streaming或RTP把音频交给Bridge；Bridge使用LiveKit SDK成为普通Room Participant。

Gateway不解析或转发SIP。启用该扩展时，现有SIP Server完成用户认证后，以mTLS调用Gateway；Gateway验证租户、配额和角色权限，签发短期一次性`media_ticket`并预创建Session/Room。External Audio Bridge消费ticket后才允许加入Room和传输媒体。签名Webhook只做状态同步和补偿。[LiveKit Webhooks](https://docs.livekit.io/intro/basics/rooms-participants-tracks/webhooks-events/)

如果现有SIP媒体层能输出解码PCM，首选双向gRPC Streaming；否则Bridge提供RTP适配器并负责G.711/Opus、jitter buffer和重采样。两者由部署配置单选，不同时启用。

```mermaid
flowchart LR
    Client["JsSIP类客户端"] -->|"SIP over WebSocket"| Sip["现有 SIP Server"]
    Sip -->|"gRPC/mTLS授权"| Gateway["Gateway"]
    Sip <-->|"双向PCM或RTP"| Bridge["External Audio Bridge（可选）"]
    Bridge --> Room["LiveKit Room"]
    Web["浏览器 WebRTC"] --> Room
    Room <--> Avatar["Ditto Avatar Media Worker"]
    Egress["LiveKit Egress"] <-->|"录制"| Room
```

Bridge来话对下游表现为普通Room Participant；ASR、LLM、TTS、Voice Conversion和Avatar不感知原始SIP，只看到标准`EXTERNAL_AUDIO` Pipeline与媒体帧。自托管Egress可以录制房间或单独轨道。[LiveKit Egress](https://docs.livekit.io/transport/self-hosting/egress/)

## 需要先回答的三个问题

1. 国产GPU的准确厂商、型号、显存、驱动与PyTorch/推理引擎版本是什么？“兼容CUDA”不能作为制品兼容证明。
2. 电话原媒体是否真的需要进入AI；若需要，现有SIP媒体层能否输出双向PCM，或支持哪些RTP编解码器、端口和挂断事件？
3. 录制需要合成画面、分轨音视频还是两者都要，以及保存到哪种内网对象存储？

下一步验证顺序见[决策表 15](15-decision-register.md)，部署平台候选见[选型 14](14-selection-platform.md)。
