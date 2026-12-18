# 模块间接口与参数

本文依据当前源码描述直接对接契约，不是新增接口设计。外部客户端 API 和模型服务 HTTP/WebSocket 详细字段见 [外部对接文档](external-api.md)。部署默认值见 [项目说明](../README.md#正式部署)。

详细索引：[内部方法逐项契约](#7-内部方法逐项契约) · [配置逐项说明](#8-配置参数逐项来源与校验) · [诊断字段](trace-schema.md) · [网络协议](protocol-reference.md)

## 1. 模块边界与调用顺序

| 调用方 → 被调用方 | 接口/实现 | 输入 → 输出 |
| --- | --- | --- |
| 浏览器 → Studio | [HTTP 入口](../services/studio/api/app.py)、[客户端](../services/studio/web/client.js) | SDP Offer、连接选项 → 会话 ID、SDP Answer |
| aiortc → Session | [Session.attach / AudioInput.receive](../services/studio/session/audio_input.py) | 音频 MediaStreamTrack → 16 kHz mono s16le PCM |
| Session → Turn | Turn.push/end | PCM bytes → 有界音频队列，None 表示结束 |
| Session → ModelClients | [模型适配层](../services/studio/providers/model_clients.py) | 音频队列 → ASR 文本 → LLM 文本 → TTS PCM |
| ModelClients → 模型服务 | WebSocket、HTTP/SSE、HTTP 表单 | 见下文服务契约及外部文档 |
| Session → Playback → StudioTrack | [媒体模块](../services/studio/media/tracks.py) | PCM、视频帧、播放时刻 → aiortc 音视频帧 |
| Session → Trace | [诊断模块](../services/studio/diagnostics/trace.py) | 阶段事件、状态、RTP 计数 → 实时快照和轮次 JSON |
| HTTP 入口 → RTC 扩展 | [RTC 模块](../services/studio/rtc/) | SDP、配置、连接实例 → 本连接的纠错、反馈和诊断包装 |

模型服务互不直接调用，由 Studio 统一编排。默认不上传摄像头；浏览器上行音频，下行接收音视频。

### 1.1 单轮处理时序

下图从单轮开始收音展示 ASR 及后续三个处理分支。录音期间 ASR 已并行收音，完整连接与录音流程见 [外部调用时序](external-api.md#20-调用时序与参数来源)。

#### 收音和逐轮 ASR

下图描述逐轮识别。自动对话启用 `STUDIO_ASR_SESSION_STREAMING` 时，`AudioInput.stream_input` 复用会话级 WebSocket，`on_asr_segment` 按分段开始、打断或提交一轮。原声直驱直接进入 `DirectStream`。

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant B as 浏览器
    participant S as Session / Turn
    participant P as ModelClients
    participant A as FunASR
    Note over S,P: open_turn 创建轮次并启动 process
    S->>P: recognize(audio队列, trace)
    P->>A: WS开始JSON，wav_name为turn
    loop 录音期间并行收发
        B->>S: WebRTC音频
        S->>S: 重采样并push到audio队列
        P->>A: 消费audio队列，发送PCM
        A-->>P: 在线预览或离线段
    end
    S->>S: stop、VAD或限制触发end
    S->>P: audio队列尾部写入None
    P->>A: 发完剩余PCM
    Note over P: 此时设置8秒截止时间
    P->>A: 结束JSON，is_speaking=false
    A-->>P: 满足终稿判定的结果
    P-->>S: 返回离线段拼接的text
```

[静态 SVG 预览](diagrams/module-interfaces-1.svg)

#### 分句开启且未配置 Renderer

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant S as Session
    participant P as ModelClients / 句子队列
    participant L as LLM
    participant T as TTS
    participant M as Playback / StudioTrack
    opt 本会话尚未缓存内置视频
        S->>P: render空PCM，解码内置视频
        P-->>S: RenderedVideo
    end
    S->>S: 创建容量2的句子队列
    par LLM任务
        S->>P: queue_reply_sentences
        P->>L: SSE聊天请求
        L-->>P: 增量content
        P->>P: 切句入队，正常结束放None
    and TTS任务
        S->>P: synthesize_sentences
        loop 逐句消费，直到None
            P->>T: tts_text为该句
            T-->>P: 完整单句PCM
            P->>S: receive_pcm追加共享缓冲
            opt 尚未建立Playback
                S->>M: schedule，finished=false
            end
        end
    end
    S->>M: 两任务结束后finished=true
    Note over M: 从schedule起独立发送媒体，可与生成合成重叠
    M-->>S: PCM读完后audio_done
    S->>S: 150ms检查、标记complete、保存诊断
```

[静态 SVG 预览](diagrams/module-interfaces-2.svg)

#### 分句关闭且未配置 Renderer

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant S as Session
    participant P as ModelClients
    participant M as Playback / StudioTrack
    S->>P: reply(text, trace)，等待完整回复
    P-->>S: reply
    opt 本会话尚未缓存内置视频
        S->>P: render空PCM
        P-->>S: RenderedVideo
    end
    S->>P: synthesize(reply, trace, receive_pcm)
    loop 接收该次TTS的HTTP音频块
        P->>S: receive_pcm(part)，追加共享缓冲
        opt 无Playback且累计达到约120ms音频
            S->>M: schedule，finished=false
        end
    end
    P-->>S: 完整PCM
    alt 已经建立Playback
        S->>M: finished=true
    else 短音频尚未调度
        S->>M: schedule，finished=true
    end
    Note over M: 从schedule起持续发送媒体
    M-->>S: PCM读完后audio_done
    S->>S: 150ms检查、标记complete、保存诊断
```

[静态 SVG 预览](diagrams/module-interfaces-3.svg)

#### 批量 Renderer 的兼容播放路径

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant S as Session
    participant P as ModelClients
    participant R as Renderer
    participant M as Playback / StudioTrack
    S->>P: reply，等待完整回复
    P-->>S: reply
    S->>P: synthesize，不传接收回调
    P-->>S: 完整PCM
    S->>P: render(pcm, trace)
    P->>R: POST /render，整轮WAV
    R-->>P: 完整MP4
    P->>P: 解码视频
    P-->>S: RenderedVideo
    S->>M: schedule完整音视频，finished=true
    M-->>S: PCM读完后audio_done
    S->>S: 150ms检查、标记complete、保存诊断
```

[静态 SVG 预览](diagrams/module-interfaces-4.svg)

以上为成功路径；异常/取消会跳过未执行步骤，统一进入 process 的 finally 尝试收集 RTP 和保存快照，只有保存成功才更新 last_saved_turn。媒体轨从调度后独立运行，不需要等待图中下一条 HTTP 请求。

### 1.2 进程内参数与对象来源

同名的 `session` 在不同接口中可能是对象或 ID：`StudioTrack(session, ...)` 接收 Session 对象；`Turn(session)` 和 `Trace(session, ...)` 接收 Session.id 字符串；HTTP 的 `{session}` 接收 rtc 响应中的同一个 ID。

| 参数/对象 | 创建或计算位置 | 传递给谁 |
| --- | --- | --- |
| settings | 启动入口调用 Settings.load()，读取环境变量/密钥并校验 | create_app、ModelClients、Session、RTC 策略 |
| http / providers | HTTP 应用生命周期创建共享 aiohttp.ClientSession，再创建 ModelClients(http, settings) | 所有会话复用 ModelClients 与连接池 |
| pc | WebRTCConnection 用服务端 ICE 配置创建 RTCPeerConnection | RTC 扩展与媒体轨注册，Session 通过 MediaConnection 获取状态和统计 |
| Session.auto_mode | rtc 请求的 auto，仅 true 开启 | AudioInput.receive/process_input 判断录音模式 |
| Session.id | Session 构造时 uuid.uuid4().hex | SessionManager 的会话键、rtc 响应、Turn、诊断目录 |
| track | aiortc 的 track 回调提供远端音频 MediaStreamTrack | Session.attach，再由 receive 调用 track.recv |
| data / input_rate | data 来自 receive 重采样后 PCM；input_rate 来自原始 frame.sample_rate | Turn.push；后者用于诊断 |
| turn / audio | Session.open_turn() 创建 Turn(self.id)；Turn 创建有界 audio 队列 | Conversation.process_turn()，再交 ModelClients.asr.recognize |
| trace / identifier | Turn 创建 Trace(session ID, uuid.uuid4().hex) | 本轮所有 ModelClients、Playback 与诊断调用共用 |
| end(reason) | 手动 stop 默认 user；VAD、计时器、队列压力、关闭/失败调用点提供原因字符串 | input.end 事件及录音终止流程 |
| text | recognize() 拼接 ASR 离线段返回 | reply 或 queue_reply_sentences |
| sentences / sentence | stream_reply() 或 synthesize_and_play() 创建容量 2 的队列；queue_reply_sentences 从 LLM 增量切句 | synthesize_sentences 消费 sentence |
| reply / text（合成参数） | reply() 收集完整 LLM 回复；分句模式则取 sentence | synthesize，再变为 TTS tts_text |
| on_pcm / on_chunk | Conversation.synthesize_and_play 内定义 receive_pcm 闭包，捕获 pending、trace 和视频 | ModelClients 回调时向同一 bytearray 追加 PCM |
| mark_first_bytes | synthesize 默认 true；分句消费端按是否为首个有音频的句子传入 | 控制是否记录首次 TTS 字节事件 |
| pcm | TTS HTTP 响应累计所得，或 ModelClients 的文本缓存命中所得 | Playback.pcm，或 render() 包装 WAV |
| RenderedVideo.frames / fps / loop | decode_video 解码；fps 读视频流，loop 为内置素材调用时传 true | Session.demo_video / Playback.video |
| Playback.starts / trace / video / pcm | Conversation.schedule 用单调时钟+0.04，关联本轮 trace、准备好的视频和 PCM | 两个 StudioTrack.recv 读取同一 Playback |
| finished | 完整结果 schedule 默认 true；流水开始 false，合成完成设 true | 音频轨判断缓冲是否还会增长 |
| audio_done / underrun_frames | Playback 默认创建 Event 和 0；音频轨读完后置位，缺数据时累加计数 | Session 等待结束并记录 media.end |
| StudioTrack.kind / sample_rate | offer 处理函数分别传 audio/video；音频传 settings.tts_sample_rate | recv 计算采样节拍和输出帧 |
| Trace.mark(stage, **fields) | 各处理调用点显式提供阶段名和上下文；mark 内计算相对时间 | snapshot 推导耗时与模块状态 |
| Trace.snapshot(live) | trace HTTP 接口传 true；start/stop/save 使用默认 false | 决定是否附加文本预览 |
| Trace.save(directory) | Session 传 settings.data_dir | 写入 directory/Session.id/Trace.identifier.json |
| uplink_loss / repair_options | offer 从请求体取值，经 UplinkLoss.parse / RepairOptions.parse 校验补默认 | 对当前 pc 安装弱网模拟与纠错扩展 |
| RTC 配置及 diagnostics | settings 与 Offer SDP 来自启动配置和 rtc 请求；诊断 writer 按开关创建 | 当前连接的协商、恢复、反馈和落盘 |

## 2. 录音与 ASR 输入契约

| 接口/参数 | 类型 | 约定 |
| --- | --- | --- |
| Session.attach(track) | MediaStreamTrack | 只接入音频轨，启动异步接收 |
| track.recv() | await → av.AudioFrame | 保留原始 sample_rate 作为诊断字段，实际输入重采样为 16000 Hz |
| Turn.push(data, input_rate) | bytes, int | data 必须为单声道 s16le PCM；input_rate 是原轨采样率 |
| Turn.audio | asyncio.Queue | 最大 101 项；100 项音频之外保留一个 None 终止标记位置 |
| Turn.end(reason="user") | str | 幂等结束录音，更新 processing 状态并投递 None |
| ModelClients.asr.recognize(audio, trace) | 队列, Trace → str | 并行发送 PCM、接收 ASR；只返回拼接后的离线终稿 |

每轮最多 480000 字节（15 秒）；同时有 15 秒墙钟录音计时器。队列积压达到 100 项时终止，原因 asr_backpressure；若 recognize 正常返回，该轮随后以 asr_input_overload 失败；若 ASR 先异常则记录其实际错误。ASR 发送累计至少 1920 字节（60 ms）后发一条二进制消息，结束前发送剩余字节。

逐轮自动模式的开轮 RMS 门槛为 350，持续有声门槛为 60 ms，触发前最多回填 9 个 PCM 块。Demo 自动模式持续向 FunASR 送音。旧轮处理或播放时，新分段的首个非空识别结果会停止旧回复。新轮沿用同一分段，收到 `slice_type=2` 的最终文本后提交一次。两种模式都限制单轮时长。

## 3. 文本生成与 TTS 流水接口

| 方法 | 输入 | 输出/回调 |
| --- | --- | --- |
| reply(text, trace) | ASR 终稿 str | await → 完整回复 str |
| queue_reply_sentences(text, trace, sentences) | 终稿、诊断、句子队列 | 向队列写入 str，正常结束写入 None |
| synthesize_sentences(sentences, trace, on_pcm) | 同一个队列、同步回调 | 每句串行合成，调用 on_pcm(pcm)，无返回音频值 |
| synthesize(text, trace, on_chunk=None, *, mark_first_bytes=True) | 文本、诊断、可选同步回调 | await → 完整 PCM bytes；回调可在接收中追加数据 |
| render(pcm, trace) | PCM bytes | await → RenderedVideo |

分句路径仅在 tts_sentence_streaming=true 且 render_url 为空时启用。LLM 与 TTS 通过容量为 2 的句子队列连接，形成背压；句末标点切分，累计达到 48 字符时尝试在后半段分句标点处切开，否则按 48 字符截断。结束提交尾段，只有标点的片段不合成。

三个自带 TTS 的 HTTP 接口均等待单次完整合成后返回，分句流水让后续生成、合成与已有音频播放重叠。on_chunk 是客户端接收回调，不代表模型正在逐样本输出。失败由 TaskGroup 取消协作任务，不保证异常时队列仍收到 None。

Settings 的 TTS 缓存默认关闭，Compose 可覆盖；缓存键是完整文本，命中调用同样的回调。缓存为 ModelClients 实例共享的进程内 LRU，更新引擎或音色应重建进程。

## 4. 服务之间的网络契约

| 方向 | 配置与请求 | 必须匹配的格式 |
| --- | --- | --- |
| Studio → FunASR | ASR_URL；逐轮 WebSocket 2pass，Demo 自动模式每会话一条连接 | 16000 Hz、mono、s16le；开始/结束 JSON，离线分段及终稿 JSON |
| Studio → LLM | LLM_BASE_URL + /chat/completions | JSON messages；stream=true；SSE choices[0].delta.content |
| Studio → TTS | TTS_URL + /inference_sft | tts_text/spk_id 表单；裸 PCM，与 TTS_SAMPLE_RATE 一致 |
| Studio → Renderer | RENDER_URL + /render | 整轮 audio/wav → 完整 video/mp4 |
| 浏览器/Studio → TURN | TURN_URL / STUDIO_SERVER_TURN_URL | ICE 配置中的 urls、username、credential |

完整字段、示例及服务错误见 [外部对接文档](external-api.md#3-替换或直接调用模型服务)。正式 Compose 使用宿主机回环地址；Demo 使用容器 DNS 地址，不能把容器内部地址直接交给远程浏览器。

## 5. 播放缓冲与媒体轨

| 数据结构/字段 | 类型 | 语义 |
| --- | --- | --- |
| RenderedVideo.frames | list | 解码后的 av.VideoFrame，统一为 480×270 yuv420p |
| RenderedVideo.fps | float | 源视频帧率，允许 1–60，缺省 25 |
| RenderedVideo.loop | bool=false | 内置视频为 true；外部渲染为 false |
| Playback.starts | float | asyncio 单调时钟时间，Session 安排在当前时间后 40 ms |
| Playback.pcm | bytes / bytearray | 当前 TTS 采样率的 mono s16le；流水模式持续追加同一 bytearray |
| Playback.video / trace | RenderedVideo / Trace | 本轮视频及诊断对象 |
| Playback.finished | bool=true | true 表示 PCM 不再增长 |
| Playback.audio_done | asyncio.Event | 音频已读完且 finished 后置位，决定本轮播放结束 |
| Playback.underrun_frames | int=0 | 尚未生成完且音频不足时补静音的帧数 |
| StudioTrack(session, kind, sample_rate=22050) | kind=audio/video | recv() 返回 av.AudioFrame / av.VideoFrame |

两个媒体轨独立调度，首视频帧可能先于首音频帧或反之，接口不保证首帧顺序。音频每秒 50 帧，普通播放的视频每秒 25 帧，直驱和流式对话的视频每秒 20 帧。音频每帧样本数为 sample_rate // 50，视频时钟为 90000。等待期间发送静音/黑帧。普通模式累计约 120 ms PCM 后安排播放，分句模式收到首句 PCM 即安排。播放完成以音频为准，非循环视频结束后保持末帧。

上述 `Playback` 用于兼容路径。`RENDER_URL` 为空时，首次解码内置 `demo.mp4` 并按会话复用；非空时，等待整段回复、TTS 与 MP4 后播放。

配置 `STUDIO_DIRECT_RENDER_URL` 时，直驱使用 `DirectStream`。原声和口型按同一个 40 ms 时隙与 Renderer 配对，首批音频的目标缓冲为 560 ms。上行暂时无音频时继续送静音，Renderer 断连后重连。对话启用 `STUDIO_RENDER_REPLY_STREAMING` 时使用 `ReplyStream`，按会话维持动态待机，逐句合成回复，首轮渲染缓冲目标约 320 ms。插话时清除待发送的旧回复。Wav2Lip 的两种流式输出均为 720 × 1280，WebRTC 视频轨按 50 ms 节拍从共享时隙取帧。

## 6. 生命周期、错误与诊断

成功路径通常为 recording → processing → playing → complete，失败为 failed，取消为 cancelled。分句播放可与 LLM/TTS 重叠。`Conversation.process_turn` 的超时为 150 秒。逐轮 ASR 发送结束指令后最多等 8 秒，会话级 FunASR 在连接关闭时等待 3 秒。模型 HTTP 请求总超时为 75 秒。

ProviderError 携带适配器原因，例如 asr_failed、asr_closed_before_final、asr_no_speech、llm_returned_error、llm_empty_response、tts_audio_too_long、tts_invalid_pcm、tts_no_speakable_text、render_video_too_large、render_invalid_fps、render_no_frames。其他异常记录类型名；轮次错误通过 trace 的 failure 事件暴露，不转换成创建会话接口的同步错误。

Trace.mark(stage, **fields) 记录相对毫秒；snapshot(live=False) 返回结构化状态，live=true 才附文本预览；save(directory) 写入 directory/<session>/<turn>.json。诊断字段详见外部文档。

Session.close() 幂等结束录音、取消采集/处理任务、保存诊断、关闭 WebRTC 与抓包写入。连接 failed/closed 或一小时租期结束会回收会话。RTC 扩展依赖固定 aiortc 1.15.0 的私有接口，升级时需要重新验证；协商能力不等于实际恢复效果。

## 7. 内部方法逐项契约

以下为模块之间实际调用的方法；每个参数的来源均由调用方负责满足，进程内通常没有 HTTP 那样的统一类型/范围校验。表中的“无返回值”指 Python None；协程必须 await 或由 Task 创建。异常通常由 Conversation.process_turn 归集为失败事件；取消必须继续传播以便资源回收。

### 7.1 配置和对象创建

会话管理与 SIP 独立通话的分阶段接入范围见 [SIP 接入计划](sip-plan.md)。

| 接口 | 功能/调用方 | 参数含义、来源、约束 | 返回与副作用 |
| --- | --- | --- | --- |
| Settings.load() | 程序启动构造配置 | 无参数；读取环境和 STUDIO_SECRETS_DIR 中的密钥；详细默认/范围见第 8 节 | Settings 不可变实例；范围/依赖不满足抛 ValueError，数值字符串无法转换也失败 |
| Settings.ice_servers(session_id, *, server=False) | ICE HTTP 路由或 offer 为媒体栈取得配置 | session_id:str，此项目分别传用途常量 browser/server，不是 Session.id；server:bool，true 时应用服务端 TURN 覆盖 | list<dict>，空或单项；无 URL 返回 []；有 URL 计算临时凭据，不测试连通性 |
| create_app(settings) | 入口创建 HTTP 应用 | settings:Settings，上一步实例；必须有可写 data_dir 和正确服务配置 | aiohttp Application，闭包持有 sessions/capture_writers；生命周期中创建共享 HTTP/ModelClients，退出关闭会话 |
| ModelClients(http, settings) | 应用生命周期调用 | http:共享 aiohttp.ClientSession，total=75s；settings:同一配置实例 | ModelClients；创建按文本键的进程内 OrderedDict 缓存，所有会话共用 |
| [SessionManager](../services/studio/session/session_manager.py).create(connect, providers, settings, *, auto, direct, video, lease_seconds) | 接入端在事件循环内创建会话 | connect 是无参连接工厂，WebRTC 租期 3600 秒 | 满载时抛 SessionLimitReached。close(id) 合并重复释放，清理完成后归还名额 |
| Session(connection, providers, settings, *, auto=False, direct=False, video=True) | SessionManager 创建 | [MediaConnection](../services/studio/media/connection.py) 由接入端实现，ModelClients 可共享 | 独立采集、VAD、播放和轮次状态。纯音频对话跳过头像、视频渲染和视频首帧检查 |
| Turn(session) | Session.open_turn 创建轮次 | session:str，Session.id，正常 32 位 hex；不是 Session 对象 | Turn；创建 Trace、101 容量队列、15 秒 end 定时器 |
| Trace(session, identifier) | Turn 构造诊断 | 两个 str；前者连接 ID，后者新生成轮次 UUID | Trace；初始 recording，记录 UTC/单调起点，追加 input.start |

Settings 构造器允许代码直接传字段，只有 load() 执行环境变量校验；测试中的手工实例不代表部署可接受同样的非法值。

### 7.2 采集、分轮与清理

| 接口 | 功能/调用时机 | 参数定义与来源/范围 | 返回、状态和错误 |
| --- | --- | --- | --- |
| Session.attach(track) | aiortc track 事件到达时 | track:远端 MediaStreamTrack，HTTP 层仅对 kind=audio 调用；必须支持 await recv() | 无返回值；采集任务不存在/已结束才新建 receive Task，重置 capture_ended |
| AudioInput.receive(session, track) | 后台消费输入轨 | track:attach 传入；recv 产 av.AudioFrame，带 sample_rate | 无返回值；重采样 mono/s16/16000，转 bytes；MediaStreamError 结束输入，ValueError/RuntimeError 标 overload；finally capture_ended=true |
| Session.process_input(data, sample_rate) | 自动模式每个重采样块 | data:bytes，mono/s16le/16k，应为偶数字节；sample_rate:int 原轨率，只作 push 诊断 | 无返回值；RMS/VAD 达门槛 open_turn；忙且已结束录音就忽略新输入，不打断回复 |
| Session.open_turn() | begin 或自动 VAD | 无参数；调用方应先确认可开始，方法本身不重复校验 busy | 返回新 Turn；替换 self.current_turn，创建 process_turn 任务 |
| Session.begin() | HTTP start 调用 | 无参数；使用当前 connection/audio_capture_task/turn_task | 返回基础快照；未 connected/采集无效/上一轮忙抛 ValueError，路由转 409 |
| Turn.push(data, input_rate) | receive 或 VAD 回填 | data:16k mono s16le bytes；input_rate:int 原轨 Hz；数据按剩余额度截断；首块记录 input.first_frame | 无返回值；已结束则忽略；100 项积压时 overload 并 end；total 达 480000 则 end(duration_limit) |
| Turn.end(reason="user") | stop、VAD、定时器或退出 | reason:str，由调用点提供固定原因；HTTP 不能随意传 reason；枚举见诊断字典 | 无返回值；仅首次有效，取消定时器、processing、记录 input.end，put_nowait(None) |
| Session.busy | 查询任务是否进行中 | property，无参数，读取 self.turn_task | bool；Task 未 done 为 true，不从 status 判断 |
| WebRTCConnection.rtp_snapshot() | process 起点与 finally | 无参数，await pc.getStats() | list<dict>，仅选 type 以 rtp 结尾报告，字段原样取值；计数/单位见诊断字典 |
| Session.close() | DELETE、连接 failed/closed、租期/应用退出 | 无参数，使用本对象资源 | 幂等；结束输入、取消/等待任务、补存诊断、通过 connection.close() 释放传输及诊断；返回 None，IO 等异常可传播 |

输入队列不按“每项固定 20 ms”作保证，100 项是块数限制；maxsize=101 是为 None 留位置。自动检测持续有声/静音按重采样后的样本数换算，不能将原始 input_rate 再用于这些 PCM 的时长计算。

### 7.3 Conversation.process_turn()：单轮编排

- **功能**：消费已创建的 turn，运行 ASR→LLM→TTS→视频准备→媒体播放，保存诊断；在录音期间就开始
- **参数 turn**：Turn 对象，由 open_turn 创建；内部 trace/audio/overloaded 使用同一对象，不能换成轮次 ID 字符串
- **返回**：正常结束 None；业务结果通过 self.playback、Trace 及落盘 JSON 表达，不返回回复文本给 HTTP
- **约束**：总协程超时 150 秒；sentence_streaming=settings.tts_sentence_streaming and not settings.render_url；分支实际顺序见图
- **异常**：CancelledError 标 cancelled 后重新抛；其余异常标 failed，ProviderError 使用原原因，否则用异常类型名；异常通常被消费，不直接使后续 GET trace 变 HTTP 500
- **finally**：清空 playback，尽力记录 RTP 最终快照，再 await trace.save(data_dir)，保存成功才设置 last_saved_turn；保存异常仍可让 Task 失败
- **边界**：播放完成等待 max(17, audio_seconds+2) 秒，在 TTS/渲染调度路径之后进入该等待；不是全轮统一音频上限

### 7.4 ModelClients.asr.recognize(audio, trace)

| 参数/返回 | 类型、来源、约束 | 含义 |
| --- | --- | --- |
| audio | asyncio.Queue<bytes或None>，Turn.audio | bytes 为重采样 PCM，None 表示输入已结束；不是 WebSocket 对象 |
| trace | Trace，当前 Turn.trace | 用 identifier 作为 wav_name，写首文字和 asr_preview |
| 返回 text | str，由离线段拼接 | 正常至少一段非空离线文本；不附标点/翻译/会话历史处理 |
| 失败 | ProviderError / WS/JSON/Timeout 异常 | asr_failed、asr_closed_before_final、asr_no_speech 或依赖异常；精确判定见协议字典 |

内部 sender 和接收协程并行，finally 取消并等待 sender，防止连接退出后仍消费队列。网络配置字段、WS 的每个键及范围见 [ASR 协议](protocol-reference.md#2-funasr-websocket-2pass)。

### 7.5 LLM 与分句接口

| 方法/参数 | 类型、来源/默认/范围 | 功能、返回或副作用 |
| --- | --- | --- |
| _reply_chunks(text, trace) | text:str，ASR 终稿；trace:本轮 Trace | 内部异步生成器，yield 非空 SSE content:str；写 reply_preview/first_token；不是公共 HTTP 响应 |
| reply(text, trace) | 同上，无额外参数 | await 返回拼接+strip 后回复 str；不带历史 |
| queue_reply_sentences(text, trace, sentences) | text:str；trace:Trace；sentences:process 创建的 Queue(maxsize=2) | 返回 None；写 llm.start/end，将切句结果 str 放队列，正常尾部写 None |
| synthesize_sentences(sentences, trace, on_pcm) | 同队列；同 Trace；on_pcm:同步 callable(bytes)，由 process.receive_pcm 提供，无默认值 | 串行 await synthesize；每句完整 PCM 后调用 on_pcm；累计记录 tts.end bytes；没有可发声句子抛 tts_no_speakable_text |

queue_reply_sentences 的切句参数是模块常量，不从调用者传入：句末符号含中文句号/问号/叹号/分号、英文 ! ? ;、换行和后接空白的点；48 字符仍无可用句末时优先在后半段分句标点/空白处切，否则硬切。按 any(char.isalnum()) 过滤只有标点的片段。异常中止不保证写 None，TaskGroup 必须取消另一任务，不能让消费者无限等待。

### 7.6 ModelClients.tts.synthesize 与 PCM 回调

| 参数 | 类型/默认/来源 | 含义、范围与副作用 |
| --- | --- | --- |
| text | str，完整 reply 或单个 sentence | 作为缓存键并提交 tts_text；适配器不自行做 240 字符截断，服务端可 400 |
| trace | Trace，当前轮次 | 写缓存命中和首次音频事件 |
| on_chunk | callable(bytes) 或 None，默认 None | process.receive_pcm 闭包；每次收到一块时同步调用，返回值忽略；不能传 async 函数而期待自动 await |
| mark_first_bytes | keyword-only bool，默认 true | 分句消费者首句 true、后续 false，避免多次记录首次字节；不是 TTS 请求字段 |
| 返回值 | bytes | 完整该次 PCM；空、奇数字节、超最大长度拒绝 |
| 缓存命中 | text 完全相同，且已有缓存 | move_to_end，记录 cache_hit；可一次性回调完整 PCM，不再访问 TTS |
| 缓存写入 | 成功后且 cache_size 非 0 | 超容量淘汰最旧项；不按 session 隔离，不持久化 |

回调发生在全体音频最终非空/偶数字节校验前，块不保证样本对齐；上游最终失败前也可能已调度部分音频。回调中 pending 为 bytearray，append 后直接供媒体轨读取；普通模式积累约 120 ms 才 schedule，分句模式首句即 schedule。PCM 格式/限制/服务错误见协议字典。

### 7.7 render、decode_video 与输出轨

| 接口/字段 | 参数类型与来源/范围 | 功能、返回及约束 |
| --- | --- | --- |
| ModelClients.renderer.render(pcm, trace) | pcm:bytes，TTS 完整结果；无 Renderer 时传 b""；trace:本轮对象 | await 返回 RenderedVideo；无配置时解码 assets/demo.mp4，loop=true；有配置包装 WAV 请求完整 MP4 |
| decode_video(data, *, loop=False) | data:Path（内置文件）或 bytes/bytearray（MP4 Body）；loop:bool，内置调用 true | 同步函数，由 asyncio.to_thread 执行；取第一视频流、fps/帧数限制、转 480×270，返回 RenderedVideo |
| Conversation.schedule(trace, video, pcm, *, finished=True) | Trace；RenderedVideo；bytes/bytearray；finished:bool，由合成完成状态决定 | 无返回值；建立 Playback，starts=loop.time()+0.04，status=playing，记 media.start/scheduled |
| StudioTrack(session, kind, sample_rate=22050) | session:Session 对象；kind:str/audio或video，由 offer 写死；sample_rate:int 配置实际 PCM 率 | 创建 MediaStreamTrack；audio 使用 rate//50 样本，普通 video 使用 90000//25 时间步，流式 video 使用 90000//20 |
| StudioTrack.recv() | 无参数，aiortc 异步反复调用 | await 返回 AudioFrame/VideoFrame，等待时静音/黑帧；本轮首次激活写媒体首帧事件 |
| Playback.audio_done | asyncio.Event，默认新建未置位 | 音频 finished 且读完后由音频轨 set；Session 等待结束，视频不独立决定轮次结束 |
| Playback.underrun_frames | int>=0，初始 0 | finished=false 且缓冲不足完整帧时补静音并累加；不推进 PCM 读取游标 |

数据类全部字段及 RenderedVideo loop 语义见第 5 节。内部 PTS 单调、time_base=1/rate，不是 UTC；外部 RTP 编码时钟由 aiortc 转换。媒体轨只发送已调度轮次，不能靠 GET trace 驱动发送。

### 7.8 Trace 与原子保存接口

| 接口 | 参数的含义、来源和限制 | 返回/副作用 |
| --- | --- | --- |
| Trace.mark(stage, **fields) | stage:str 调用点的事件名；fields 任意可 JSON 序列化上下文，当前目录见诊断字典 | None；追加 ms/stage/fields，fields 不应覆盖已有基本键造成歧义 |
| Trace.snapshot(*, live=False) | live:bool，HTTP trace 传 true；start/stop/save 默认 false | dict，复制 events 列表并计算耗时/模块/RTP 差值；不复制所有嵌套对象，不是持久化操作 |
| Trace.save(directory) | directory:Path，settings.data_dir；session/turn 来自 Trace | await None；写 directory/session/turn.json；先生成 snapshot 默认不带预览 |
| write_atomic(target, content) | target:Path，save 拼接结果；content:str，JSON ensure_ascii=false/indent=2 | 同步 None；创建父目录，先写同名 .tmp，再 replace；在线程调用，避免读到半文件 |

完整响应、所有 duration 键、事件额外参数及文件字段见 [诊断字典](trace-schema.md)。

## 8. 配置参数逐项来源与校验

下表为 **Settings.load 的代码默认**，Compose 可覆盖。环境变量均为字符串；布尔开关通常仅值 "1" 表示 true，"true" 不等效。以下不虚构代码没有执行的 URL/端口长度验证。

| 环境项 → Settings 字段 | 类型/代码默认与范围 | 功能与来源约束 |
| --- | --- | --- |
| STUDIO_PORT → port | int/29400；代码未做 1–65535 显式检查 | HTTP 端口及本机 Origin 白名单端口；网络绑定阶段仍可拒绝非法值 |
| STUDIO_ORIGIN → origin | str/空；去末尾 / | 浏览器页面允许来源，由部署方提供 |
| ASR_URL → asr_url | str/ws://127.0.0.1:11095 | ASR WS 完整地址，load 不额外验证 scheme |
| TTS_URL → tts_url | str/http://127.0.0.1:15000 | 拼接 /inference_sft；部署方提供，代码不自动去末尾 / |
| TTS_SPEAKER → tts_speaker | str/中文女 | 提交 spk_id；Compose 使用 ZH 才匹配自带 MeloTTS，load 不验证引擎音色集合 |
| TTS_SAMPLE_RATE → tts_sample_rate | int/22050；16000、22050、24000、32000、44100、48000 | 解释裸 PCM，必须匹配服务真实采样率 |
| RENDER_URL → render_url | str/空；strip 并去末尾 / | 空用内置素材，否则拼接 /render |
| LLM_BASE_URL → llm_url | str/DashScope compatible-mode/v1；去末尾 / | 拼接 /chat/completions；含 dashscope.aliyuncs.com 且无 key 时启动失败 |
| LLM_MODEL → llm_model | str/qwen-plus | 传 model，上游校验是否可用 |
| STUDIO_SECRETS_DIR | Path//run/studio-secrets | 密钥读取目录，不存为 Settings 字段；文件缺失返回空字符串 |
| qwen_api_key 文件 → llm_key | str/空，strip | 文件名固定；非空发 Bearer，不从环境 LLM_API_KEY 自动读取 |
| TURN_URL → turn_url | str/空 | 浏览器 TURN URI；有需要时必须挂 turn_secret |
| STUDIO_SERVER_TURN_URL → server_turn_url | str或None/未设置 | None 复用浏览器 URL，"" 禁服务端 TURN，非空覆盖 |
| turn_secret 文件 → turn_secret | str/空，strip | 只在浏览器或服务端配置需要 TURN 时读取，必须非空 |
| STUDIO_ICE_RELAY_ONLY → browser_ice_relay_only | bool/false，仅 "1" | true 必须同时有 TURN_URL，否则 ValueError |
| STUDIO_DATA_DIR → data_dir | Path//data | 持久化轮次和抓包，生命周期创建目录，权限异常会导致失败 |
| STUDIO_MAX_SESSIONS → max_sessions | 正整数，默认 4 | 进程内共享的接入上限，包含协商与清理中的会话。模型服务并发能力需单独验证 |
| STUDIO_TTS_CACHE_SIZE → tts_cache_size | int/0，0–32 | 0 关闭 LRU；Demo 明确 16 |
| STUDIO_TTS_MAX_AUDIO_SECONDS → tts_max_audio_seconds | int/15，1–60 | 每次 TTS 响应字节上限；Kokoro Demo 60 |
| STUDIO_TTS_SENTENCE_STREAMING → tts_sentence_streaming | bool/false，仅 "1" | 正式 Compose 默认 1；RENDER_URL 非空仍走整段 |
| STUDIO_RTC_DIAGNOSTICS → rtc_diagnostics | bool/false，仅 "1" | 尝试初始化明文诊断，目录创建 OSError 会记录后继续无 writer |
| STUDIO_OPUS_FEC → opus_fec | bool/false，仅 "1" | 正式 Compose 默认 1，Demo 默认 0；发送须对端支持 |
| STUDIO_OPUS_PACKET_LOSS → opus_packet_loss | int/10，1–100 | Opus 编码器预期丢包百分比，不注入网络丢包 |
| STUDIO_PCMA_PLC → pcma_plc | bool/true，仅 "1" | PCMA 波形丢包隐藏；不是带内 FEC |
| STUDIO_BIND_HOST | str/127.0.0.1 | __main__ 直接读取的监听主机，不属于 Settings；Demo 显式 0.0.0.0 |

部署覆盖来自 .env、Compose 文件组合及启动环境；不能把“代码支持某环境项”等同“当前 Compose 已透传该项”。模型专有参数 MOSS_VOICE/KOKORO_VOICE、Renderer 路径等由各服务读取，详见网络协议文档与对应 server.py，不通过 Session 构造器传入。

## 9. RTC 模块对接方法与二进制接口

这些接口接收已经建立远端描述的当前 pc；依赖 aiortc 1.15.0 私有结构。初始化顺序：原生音视频轨与视频偏好 → 音频发送策略 → 接收策略 → 视频反馈 → ExtendedMedia → 弱网包装 → install_receive → 诊断 attach → install_send → createAnswer/扩展 answer → setLocalDescription。

### 9.1 连接级安装入口

| 接口 | 参数来源、类型、范围 | 功能/返回/副作用 |
| --- | --- | --- |
| configure_audio_senders(pc, offer_sdp, settings, session_id, diagnostics=None) | pc:当前连接；offer_sdp:客户端 str；settings:Settings；session_id:Session.id 用于日志；diagnostics:writer或None | None；按 Offer useinbandfec 与配置包装 sender.send，满足条件才创建 Opus FEC 编码器；版本/编码器选项不生效会报错 |
| configure_audio_receivers(pc, settings, diagnostics=None, *, reorder_opus=False) | pc/settings/writer；直驱传 reorder_opus=true | 安装 Opus/PCMA 乱序与 FEC/PLC。直驱单独启用乱序缓冲时，FEC 协商仍由配置决定 |
| configure_video_resilience(pc, offer_sdp, diagnostics=None) | 同连接、Offer、可选 writer | None；按协商处理视频反馈和 FIR，不凭开关伪造对端能力 |
| UplinkLoss.parse(value) | rtc.uplink_loss，dict或None | 返回不可变配置；未知键、范围、类型不符合抛 ValueError，HTTP 转 400 |
| RepairOptions.parse(value) | rtc.rtp_repair，dict或None | 返回不可变配置，严格布尔/枚举，失败 ValueError |
| configure_uplink_loss(pc, config, diagnostics=None) | config:解析后的 UplinkLoss | None；off 不安装；按 target 包装音频接收/视频发送，对应记录模拟丢包计数 |
| ExtendedMedia(pc, offer, options, diagnostics=None) | pc；offer:str；options:RepairOptions；可选 writer | 创建媒体 Context、transport TWCC 状态并包装 close，关闭时取消反馈任务并输出统计 |
| ExtendedMedia.answer(description) | RTCSessionDescription，由 pc.createAnswer 返回 | 返回同类型、修改 SDP；启用 FlexFEC 时加独立 SSRC 和 FEC-FR |
| install_receive() / install_send() | 无参数，使用构造时 pc/contexts | None；分别包装当前 transport/发送器的收发路径；send 安装还启动反馈 task |
| receive_rtp(transport, contexts, data, arrival, original) | transport:当前 DTLS；contexts:该 transport 媒体上下文；data:解密 RTP bytes；arrival:底层到达 ms；original:原回调 | await None；识别 padding/RTX/RED/FEC，恢复或交付原媒体；不接受 SRTP 密文字节 |
| send_rtp(transport, ctx, p, wire) | ctx:单媒体 Context；p:aiortc.RtpPacket；wire:原始异步发送函数 | 视频分片在当前帧预算内等待，发送前更新传输时间与序号。RED/FEC 封包可能就地修改 p，返回 await None |
| VideoSendPolicy | 每条视频轨独立持有，自动模式接收 RTCP、TWCC 和重传信号 | 计算视频发送节奏、重传预算与 FEC 保护等级。临时带宽预算生效时按帧大小在编码前跳帧，最多连续两帧。音频和 RTCP 不进入视频等待路径 |

Connection 的 Context 不等于业务 session，transport 也可能被多轨共用；不要为每个 HTTP 请求重新安装包装。

### 9.2 RED/FEC 公共编解包与缓存

| 方法 | 参数定义/来源/限制 | 返回和错误 |
| --- | --- | --- |
| red_pack(primary_pt, payload, previous=()) | 主 PT:int；payload:bytes；previous:历史 (pt,timestamp_offset,bytes) 列表，offset 1–16383/块长<=1023，否则跳过 | RED bytes；调用方确保 PT 符合协商 |
| red_unpack(payload) | bytes，RED 载荷，不含 RTP 头 | (primary_pt,primary_payload,blocks)，blocks 为 (pt,offset,bytes)；截断/超过8个冗余头 ValueError |
| parity(packets) | 原始 RTP bytes 列表，1–48包，每包12–1500字节，version2 | (8字节恢复头, XOR体)；非法 ValueError |
| fec_pack(packets, flex=False) | 同上，保护序号相对偏移<48；flex:bool 默认 ULPFEC | 修复 payload bytes；FlexFEC 固定单 SSRC；调用前须满足非空/包头完整，不合法输入不保证统一 ValueError，可能先出现 IndexError/struct.error |
| fec_unpack(data, ssrc=None, flex=False) | FEC payload bytes；ULPFEC 由外部 ctx 提供保护 ssrc；FlexFEC 从 Body 解析 | (ssrc,sequences,header,body)；非法布局/掩码/体长度 ValueError |
| FecCache.add_media(ssrc, seq, data) | ssrc:uint32，seq:uint16，data:原 RTP bytes，来自接收原包/恢复包 | None，按 (ssrc,seq) 缓存，最多512条 |
| FecCache.add_fec(data, ssrc=None, flex=False) | 同 fec_unpack 输入 | 保存最近48方程并返回 recover() 的恢复 bytes 列表 |
| FecCache.recover() | 无参数 | list<原始RTP bytes>，每方程恰缺1包才恢复；最多48轮迭代，可返回空 |
| red_sequence(sequence,timestamp,delta,duration,last_sequence,last_timestamp,padding) | 当前uint16序号/uint32时间戳、RED偏移、媒体时长、历史序号/时间戳、padding序号集合，来自上下文 | 推算原序号或 None；delta 必须能被正 duration 整除，跨越最多48媒体步；不能用固定 sequence-1 代替 |
| reserve_repair_space(sender, codec) | 当前视频 sender；codec:str/video/VP8或video/H264 | None；包装下一编码帧，对大于1100字节载荷分片 |
| split_vp8(payload, limit) / split_h264(payload, limit) | 已编码载荷 bytes；limit:int，当前调用固定1100，须足够容纳编码头 | list<bytes>；保持 VP8/H264 描述符/分片语义，H264 非法聚合/格式可 ValueError |

这些函数不直接校验 HTTP 身份，也不产生新 session；二进制字段语义和位宽见 [网络协议字典](protocol-reference.md)。

### 9.3 TWCC 公共接口

| 方法 | 参数与来源/限制 | 输出/副作用 |
| --- | --- | --- |
| rtcp_parts(data) | bytes，解密后复合 RTCP | 同步迭代器 yield 每个 RTCP bytes；按 length 拆分，坏版本/截断 ValueError |
| feedback_pack(arrivals, base, end, sender, count) | arrivals:dict<uint16,float秒>，接收单调时间；base/end:uint16；sender:uint32；count:int | RTCP bytes；窗口1–512；无任何到达返回 b""；delta 超 int16 范围 ValueError；count 截为8位 |
| feedback_unpack(raw) | TWCC RTCP bytes | list<(seq,arrival秒或None)>；限制4096状态；错格式/截断 ValueError |
| TwccState(emit) | emit:同步函数，通常 writer.event 或空函数 | 状态对象，初始 target=1000000，维护发送/到达/去重缓存 |
| sent_packet(size, *, primary_video=True) | size:int，当前 len(payload)+32。音频、重传和独立修复包传 False | 返回 uint16 transport 序号，记录发送时间、估计包长和主视频标志，最多 4096 项 |
| received(seq) | seq:uint16，从 RTP 扩展解析 | None，记录首次到达，丢弃旧窗口，跨度>=512重建基线 |
| report(sender) | sender:uint32，当前 contexts[0].sender._ssrc | RTCP bytes 或 b""，保留末尾3个序号等乱序，并推进基线 |
| consume(packet, senders) | packet:反馈 RTCP bytes；senders:该 transport 下协商 TWCC 的视频发送器列表 | None，去重并估算窗口吞吐、丢包和排队趋势。按编码器接受的码率调整目标，更新 video_budget 和 budget_until，发诊断事件 |

### 9.4 RTC 诊断入口

| 方法 | 参数来源/约束 | 输出与生命周期 |
| --- | --- | --- |
| RtcDiagnostics(directory, session) | directory:settings.data_dir Path；session:Session.id str | 创建 directory/session/rtc、4096项后台队列和线程，初始化 manifest |
| event(name, **fields) | name:str 事件名；fields:可 JSON 序列化业务上下文 | None；加 utc_ns/elapsed_ns/session/event 后入队，队满增加 dropped，不阻塞媒体 |
| sdp(name, text) | name:入口固定 offer/answer；text:对应SDP字符串 | None；排队写 name.sdp 和 sdp.saved 的 SHA256；不要向此内部方法传不可信路径名 |
| packet(transport, direction, data) | transport:int 已注册索引；direction:tx/rx；data:明文 RTP/RTCP bytes | None；复制 bytes 入队，writer 包装合成 IP/UDP 后写 PCAPNG |
| watch(pc) / attach(pc) | 当前连接对象；attach 在扩展接收包装后调用 | None；监听状态、包装传输收发，attach 校验 aiortc 1.15.0 |
| close() | 无参数 | await None，幂等；恢复包装/监听，发送 STOP，等线程收尾，落 manifest |

默认诊断关闭，writer 为 None 的调用点使用空 emit；不会因没有 writer 就停用媒体纠错。队满/大小截断不应阻塞主链路；writer 初始化 OSError 可能导致本会话无诊断文件。

### 9.5 音频乱序缓冲与解码工作线程

| 接口/参数 | 来源、类型、范围/默认 | 功能与返回 |
| --- | --- | --- |
| OpusReorderBuffer(opus_pts, capacity=32, prefetch=4) | opus_pts:set<int> 当前 Opus PT；capacity/prefetch:int，安装时使用默认 | 独立窗口，其他编码回退 JitterBuffer(capacity=16,prefetch=4)；参数未做通用 HTTP 范围校验 |
| buffer.add(packet) | aiortc.RtpPacket，接收解析所得 | 跟踪 SSRC/PT/uint16序号，过滤重复/迟到，返回兼容 aiortc 的 (pli_flag, JitterFrame或None) |
| buffer.skip_sequence(ssrc, sequence) | 媒体上下文识别的 padding/FEC 序号；uint32/uint16 | 标记不应当成丢失音频的序号，可能返回推进后的 JitterFrame 或 None，不输出 PCM |
| buffer.drain() | 无参数，退出采集时调用 | 迭代输出剩余 JitterFrame，不再等 prefetch |
| OpusFecDecoder(emit=None, stats=None) | emit:同步诊断回调或空；stats:共享dict或新建 | 创建解码状态；decode(encoded) 返回 list<AudioFrame>，输出 48000Hz 双声道；close() 释放原生状态 |
| PcmaPlcDecoder(emit, stats) | 同 emit/shared stats，由 decoder_worker 创建 | decode(encoded) 返回 list<AudioFrame>，8000Hz 单声道；仅 PLC，不产生带内 FEC |
| decoder_worker(loop,input_q,output_q,emit,stats) | loop:主 asyncio loop；input_q:线程队列；output_q:轨道 asyncio 队列；诊断回调与共享统计 | 线程中消费 (codec,encoded)，输入 None 结束；跨线程提交输出帧，finally 向 output_q 放 None |

JitterFrame 除 aiortc 的 data/timestamp 外，包装层加 sequence_number、rtp_timestamp、ssrc、payload_type、reset_decoder：

| 字段 | 来源/范围/单位 | 意义 |
| --- | --- | --- |
| data | packet._data，bytes | 已提取的编码音频帧，不是裸 PCM |
| timestamp | packet.timestamp 经 aiortc 后续时间映射 | 解码输出时间基参考，不能当作 UTC |
| sequence_number | packet.sequence_number，uint16 | 跟踪包间缺口和重复 |
| rtp_timestamp | packet.timestamp，uint32，编码时钟 | 用原始 RTP 跨度核对真实音频缺口，排除额外 padding 序号 |
| ssrc / payload_type | 原 RTP uint32 / 7位PT | 判断源/编码变化 |
| reset_decoder | bool，缓冲源变更/重置标记 | 请求解码器清状态而非跨源延续预测 |

Opus 单包时长/可恢复缺口上限为 MAX_GAP=5760 样本（48k 下 120ms），不合法时失败或重置；PCMA 短缺口通过历史波形衰减填补，大缺口重置。stats 的 fec_frames/plc_frames/plc_samples/decoded_packets/resets/errors 都是累计 int，初始0；fec_frames 表示实际 FEC 解码帧数，plc_samples 单位是对应解码采样率的样本，不能把二者都按毫秒直接比较。decoder_worker 捕获 ValueError/FFmpegError 时记录错误并继续后续帧，其他异常仍会进入 finally。

## 10. TTS 服务内部适配接口

| 接口 | 每个参数含义与来源 | 返回/限制/调用方责任 |
| --- | --- | --- |
| create_tts_app(synthesize, *, engine, speakers, speaker_help, synthesis_errors=(ValueError,), **health_fields) | synthesize:各引擎同步 callable(str)->PCM bytes；engine:服务常量str；speakers:set<str>允许音色；speaker_help:str错误说明；synthesis_errors:要映射422的异常类型元组；health_fields:该服务额外健康字段 | 返回 aiohttp Application，暴露 /healthz 和 /inference_sft；Body16KiB，文本1–240；form验证后线程调用 synthesize(text)，spk_id 用于校验而不传给引擎闭包 |
| to_pcm(samples, source_rate) | samples:单声道float32样本数组，各引擎生成/读WAV后构造；source_rate:int实际源Hz，不做统一枚举校验 | bytes，PyAV 转mono/s16/22050；float归一化/有限性等由引擎调用方检查 |
| 各服务 synthesize(text) | text:str，公共层已strip并校验；引擎/音色通过闭包和服务启动配置固定 | 同步返回完整 PCM，服务锁串行模型推理；并发请求可能等待锁，不同于Qwen忙时立即503 |
| MOSS pcm_from_wav(path) | path:Path，由本请求随机UUID临时输出路径生成 | 读取完整16位1/2声道WAV，混声道并to_pcm，空/超15秒 ValueError；调用方finally删临时文件 |
| Kokoro resample(audio) | 拼接后的引擎float32数组，源率固定24000 | 调用公共to_pcm转换到22050；内部60秒限制仍适用 |

health_fields 由服务写死/启动配置提供，不接受请求覆盖。Melo 仅返回公共三字段；MOSS 额外 voice/sample_mode；Kokoro 额外 voice。引擎专属 HTTP 和响应字段见网络协议字典第4节。

### 10.1 模型服务启动配置及引擎调用参数

这些参数在各服务启动时读取，无法通过 rtc/start/表单临时覆盖；环境变量均先作为字符串读取，再按代码转 int/bool/Path。线程数等未显式检查上界的值，仍可能被依赖库拒绝，不解释为任意值可用。

| 服务/参数 | 来源、代码默认与实际限制 | 含义/去向 |
| --- | --- | --- |
| Melo MELOTTS_THREADS | int，默认4，服务未显式范围校验 | sherpa_onnx num_threads；provider固定cpu |
| Melo MODEL / sid / speed | 模块常量 /models/melotts；generate固定sid=0、speed=1.0 | 模型路径下model.onnx/lexicon.txt/tokens.txt/dict及三类rule_fsts；不是spk_id直接转sid |
| MOSS MOSS_MODEL_DIR | Path，默认/models/mosstts，要求exists | OnnxTtsRuntime.model_dir；权重布局由运行时继续验证 |
| MOSS MOSS_VOICE | str，默认Junhao | 内置音色名，允许表单集合{ZH,VOICE}；实际始终使用配置VOICE |
| MOSS MOSS_THREADS | int，默认4；OrtCpuRuntime进一步max(1,int(...)) | 模型推理线程数，不等同HTTP请求并发 |
| MOSS MOSS_SAMPLE_MODE | str，默认fixed；运行时仅strip后区分大小写识别greedy/fixed/full | 决定采样路径；未识别值按do_sample回退，当前服务do_sample=true，因此回退fixed；health返回原始配置字符串 |
| MOSS MOSS_STREAMING | bool，默认环境字符串"1"，仅"1"为true | 引擎内部帧解码方式，不改变HTTP整次合成后返回的契约 |
| MOSS MOSS_TEMP_DIR | Path，默认/tmp/moss-tts；目录须可写 | 初始化output_dir，每请求UUID.wav临时输出路径，finally删除文件 |
| Kokoro KOKORO_MODEL_DIR | Path，默认/models/kokoro | config.json、kokoro-v1_1-zh.pth、voices/<VOICE>.pt来源 |
| Kokoro KOKORO_VOICE | str，默认zf_001 | 固定voice文件路径，表单ZH为别名 |
| Kokoro KOKORO_THREADS | int，默认4，服务无额外上下界校验 | torch.set_num_threads，非法由torch拒绝 |
| Kokoro lang_code / repo_id / speed / split_pattern | 固定z / hexgrad/Kokoro-82M-v1.1-zh / 1.0 / 标点和换行正则 | KPipeline创建和每次调用的参数，不由HTTP Body传入 |
| Qwen OMP_NUM_THREADS | int，默认3，无显式范围校验 | torch.set_num_threads，控制CPU推理线程 |
| Qwen MODEL_PATH / MODEL_NAME | 固定/models/qwen / qwen2.5-0.5b-instruct | 本地模型加载与HTTP model校验，不从请求model选择其他路径 |
| Renderer WAV2LIP_SCRIPT | Path，默认/opt/wav2lip/inference.py | 子进程脚本，ready要求is_file |
| Renderer WAV2LIP_CHECKPOINT | Path，默认/models/model.pth | 子进程--checkpoint_path，ready要求is_file |
| Renderer WAV2LIP_FACE | Path，默认/assets/avatar.png | 子进程--face，ready要求is_file |
| Renderer fps / 超时 | 固定25 / 60秒 | 子进程--fps及wait timeout；脚本/权重/形象路径宜绝对路径，代码未强制但子进程工作目录是新临时目录 |

### 10.2 MOSS 服务与 OnnxTtsRuntime 的实际对接

来源：[server.py](../services/mosstts/server.py)、[onnx_tts_runtime.py](../services/mosstts/runtime/onnx_tts_runtime.py)、[ort_cpu_runtime.py](../services/mosstts/runtime/ort_cpu_runtime.py)。这层是进程内库调用，不是新增HTTP参数。

**构造器** OnnxTtsRuntime(model_dir, *, thread_count=4, max_new_frames=None, do_sample=None, sample_mode=None, execution_provider="cpu", output_dir=...) 的服务实参：

| 参数 | 当前来源/值、范围 | 作用 |
| --- | --- | --- |
| model_dir | MODEL_ROOT，MOSS_MODEL_DIR路径 | 解析模型与manifest，必须有运行时所需文件 |
| thread_count | THREADS，默认4，基类至少取1 | ONNX执行线程 |
| max_new_frames | 固定375，int | 声学生成帧步数上限，不是375个PCM样本，也不等于HTTP包数 |
| do_sample | 固定true，bool | 采样模式缺省选择依据，显式sample_mode可改变最终有效值 |
| sample_mode | SAMPLE_MODE配置，默认fixed | 规范化为greedy/fixed/full并写generation_defaults |
| execution_provider | 固定"cpu" | 使用本服务当前CPU执行路径 |
| output_dir | TEMP_DIR配置Path | 运行时默认输出目录，构造时mkdir |

**每次调用** runtime.synthesize(...) 的各参数：

| 参数 | 来源、当前值/默认、约束 | 含义和消费 |
| --- | --- | --- |
| text | 已strip并校验1–240字符的表单文本 | 待规范化和分块合成文本 |
| voice | 配置VOICE，默认Junhao | 选择运行时预置参考声码，不根据spk_id切换 |
| prompt_audio_path | 服务固定None | 不允许HTTP上传克隆参考音频 |
| output_audio_path | TEMP_DIR下新UUID.wav，Path | 本请求WAV落地位置；服务随后从该路径读取，finally清理 |
| sample_mode | 配置SAMPLE_MODE，默认fixed | 本次再规范化有效采样模式，健康字段不是规范化后值 |
| do_sample | 固定true | 参与模式缺省回退；有效结果为sample_mode!="greedy" |
| streaming | MOSS_STREAMING=="1" | 引擎内部流式解码开关；仍等完整WAV写完后服务返回 |
| max_new_frames | 固定375 | 更新运行时generation_defaults中的生成上限 |
| voice_clone_max_text_tokens | 服务未传，库默认75，int | 内部文本分块的token上限，与HTTP字符限制不同；库内转换int，服务未暴露范围 |
| enable_wetext | 固定false | 本次不启用WeText转换 |
| enable_normalize_tts_text | 固定true | 运行时仍做其自带TTS文本规范化 |
| seed | 服务未传，库默认None | 不逐请求重设RNG；直接调用库时可传整数种子，不是WS弱网seed |

**返回字典**不是HTTP响应：服务忽略该返回值，按传入output_audio_path读取文件。字典含 audio_path:str（实际WAV路径）、waveform:float32数组（合成波形）、sample_rate:int（codec元数据Hz）、audio_token_ids:int32数组（合并生成帧）、text_chunks:list（内部切分文本）、prepared_texts:dict（规范化结果）、sample_mode:str（有效枚举）、do_sample:bool、streaming:bool、chunk_results:list（各块内部结果）。数组形状、codec声道/采样率由加载模型决定；服务读取WAV时还检查16位/1或2声道、混mono、转22050并限15秒，不把所有库结果原样发回浏览器。
