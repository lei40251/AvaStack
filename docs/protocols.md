# 协议字段与项目术语

[HTTP 信令](#1-http-信令和连接选项) · [FunASR](#2-funasr-websocket-2pass) · [Renderer](#5-renderer) · [项目术语表](#项目术语表)

本文按“字段含义、来源、范围、消费方式”描述当前集成，供 [外部 API](api.md) 与 [内部接口](modules.md) 引用。**固定值**指当前 Studio 实际发送值；**协议可能支持**不代表项目已经暴露为可配置参数；未校验的字段不虚构上限或默认值。

源码依据：[Studio 路由](../services/studio/api/app.py)、[ModelClients](../services/studio/providers/model_clients.py)、[配置](../services/studio/config.py)、[TTS 公共层](../services/common/tts/tts_common.py)、[Qwen](../services/qwen/server.py)、[Renderer](../services/renderer/service.py)、[RTC](../services/studio/rtc)。

## 1. HTTP 信令和连接选项

### rtc JSON 顶层字段

| 字段 | 类型/是否必需/范围 | 含义与来源 | 服务端如何使用/缺省行为 |
| --- | --- | --- | --- |
| type | string/必需/offer | 浏览器 localDescription.type；SDP 描述类型 | 不等于 offer 则 400 |
| sdp | string/必需/无单独长度上限，受 128 KiB 整体 Body 限制 | localDescription.sdp，含媒体能力、ICE、DTLS 等协商信息 | aiortc 解析并 setRemoteDescription；空字符串虽通过类型检查仍不构成有效 Offer |
| auto | 约定 boolean/可省/true 或 false | 集成方的自动分轮开关；自带网页固定 true | 仅 `body.get("auto") is True` 开启；缺失/null/1/"true" 均不会开启，不是严格类型报错 |
| uplink_loss | object/null/可省 | 用户弱网测试选项；前端模式、目标、百分比、突发长度输入 | 缺失/null 补默认；对象未知键拒绝；非对象拒绝 |
| rtp_repair | object/null/可省 | 用户 RTP 纠错选项；前端由一个 repairMode 派生三项 | 缺失/null 补默认；未知键/非对象拒绝 |
| session（如果额外发送） | 无业务定义 | 不应由客户端生成 | 顶层未实现未知字段统一拒绝，session 被忽略，不用于恢复已有会话 |

顶层其他未使用字段同样没有已定义业务效果。与之不同，uplink_loss/rtp_repair 的未知键会被显式拒绝。

### uplink_loss 每个子字段

| 字段 | 类型/默认/允许范围 | 含义、来源 | 处理细节 |
| --- | --- | --- | --- |
| mode | string/off；off、random、burst | 前端 uplink-loss-mode 或集成配置；决定不丢、随机丢、周期突发丢 | off 也会校验其他字段；不可用 "none" 代替 |
| target | string/audio；audio、video、all | 前端 loss-target；audio 为上行音频，video 为下行视频 | 不控制 ASR HTTP/WS、LLM/TTS 网络故障 |
| percent | int/10；1–50 | 前端字符串经 Number 转换，或集成方整数；百分数 | type 必须为 int，布尔值拒绝；random 概率 percent/100 |
| burst_length | int/2；1–6 | 前端突发长度；每周期连续丢多少包 | 周期=max(burst_length+1, round(100*burst_length/percent))，比例为近似配置 |
| seed | int/20261205；0–4294967295 | 网页未传，后端补默认；自定义客户端可传 | 仅影响确定性随机序列，不保证不同媒体流或不同包序列的实测结果完全相同 |

当前先保留 50 包预热；音频丢在接收恢复前，视频丢在发送路径。percent 是模拟参数，不是 Opus expected_packet_loss，不是观测 packetsLost，也不是 TURN 策略。选项连接时安装，想改变需重新连接。

### rtp_repair 每个子字段

| 字段 | 类型/默认/范围 | 含义、来源与实际协商条件 |
| --- | --- | --- |
| video_fec | string/auto；auto、off、ulpfec、flexfec | 网页 RTP 纠错选项；auto 先 flexfec-03，再在同时有 video/red+video/ulpfec 时用 ULPFEC；指定模式缺能力时不强行补出能力 |
| audio_red | boolean/true，严格布尔 | 网页由 repairMode!="off" 派生；需对端 audio/red 时钟率匹配主编码且 RED 参数包含主 PT |
| twcc | boolean/true，严格布尔 | 网页由 repairMode!="off" 派生；需 Offer 同时提供对应 RTP 扩展与 transport-cc 反馈支持 |

子字段 null 不是“使用默认值”，会因枚举/布尔校验失败；只在整个对象缺失/null 或子字段未提供时补默认。Opus FEC 与 PCMA PLC 另由 Settings 控制，video_fec=off 不关闭它们。

## 2. FunASR WebSocket 2pass

### 用途、地址和连接生命周期

**功能**：Studio 通过 `ASR_URL` 获取在线预览和离线终稿。所有对话会话使用一条持续 WebSocket，按 FunASR 分段提交。原声直驱绕过 ASR。

| 项目 | 当前约定/来源 |
| --- | --- |
| URL | Settings.asr_url；正式 Compose 由 ASR_PORT 组成 ws://127.0.0.1:11095，Demo 容器地址 ws://funasr:10095 |
| WS 文本帧 | UTF-8 JSON 对象，用于配置、结束标记和识别结果 |
| WS 二进制帧 | 无音频文件头的 PCM，不是 JSON/Base64 |
| 单条接收消息上限 | Studio ws_connect 的 max_msg_size=256*1024 字节；不是全轮总量 |
| 音频输入全轮上限 | Turn 创建后 15 秒计时器；可用分段时间戳用于拒绝超过 15 秒的语音 |
| 发送聚合 | pending 至少 1920 字节即发送当前全部累计数据；末尾不足也发送，非固定每包恰好 1920 |
| 结束等待 | 发送队列读到 None、发完剩余 PCM 后发送结束 JSON。会话级连接关闭时等待 3 秒 |
| 正常关闭 | stream_recognize 返回后 async with 关闭 WS；异常/取消会取消发送任务并关闭连接 |
| 重试/心跳 | 适配器未实现业务自动重试、跨 WS 恢复；WebSocket heartbeat 为 30 秒；不能无限等待业务终稿 |

### 消息一：开始配置 JSON

```json
{"mode":"2pass","wav_name":"fedcba9876543210fedcba9876543210","is_speaking":true,"wav_format":"pcm","audio_fs":16000,"chunk_size":[5,10,5],"chunk_interval":10,"itn":false}
```

| 字段 | 类型、Studio 实际值/必需性 | 含义与来源 | 范围及对接边界 |
| --- | --- | --- | --- |
| mode | string，固定 2pass | asr_start 写死；启用在线识别并在句尾离线修正 | FunASR 还可有 offline/online，但 Studio 只按 2pass-online/offline 消费，不承诺改值可用 |
| wav_name | string，当前 session ID | 会话级连接使用 Session ID | Studio 固定 32 位小写十六进制；FunASR 一般作为标识回显，无业务方可配长度范围 |
| is_speaking | boolean，true | 表示开始/继续提供输入，由 asr_start 生成 | 后续 false 是当前 C++ 服务端实际识别的输入结束条件 |
| wav_format | string，固定 pcm | 表明 Body 为裸 PCM；配合 Session 已转换的音频 | 当前实时部署只接 PCM，不发送 wav/mp3/mp4，不用带 WAV 头的字节替代 |
| audio_fs | integer，固定 16000，Hz | AudioInput.receive 重采样目标，ModelClients 同步写 16000 | 镜像协议文档列 8000/16000；项目输入固定 16000，其他采样率不是暴露选项 |
| chunk_size | array<int>，固定 [5,10,5] | 在线模型的左上下文、当前块、右上下文延迟配置；由 asr_start 写死 | 镜像协议描述对应 300/600/300 ms；C++ 检查长度为 3 且第二项非 0，没有充分通用数值上界验证；本项目仅验证固定组合 |
| chunk_interval | integer，固定 10 | 随开始配置发送的兼容参数；通常用于某些客户端的分块发送节奏 | 当前 C++ websocket-server-2pass.cpp 未消费该键；Studio 实际发送节奏由 1920 字节聚合控制，不能据此声称网络块为 600 ms 或可调 |
| itn | boolean，固定 false | 是否启用逆文本归一化，例如数字文本格式转换；适配器写死关闭 | 镜像服务默认 true，但请求显式 false 覆盖；项目启动脚本 itn-dir 为空，也不能只改字段就保证服务具备 ITN 资源 |

上述字段没有通过 rtc 暴露给浏览器。业务方改 ASR 类型、chunk_size 或 itn 需要同步更改适配器和服务能力并验证，不能通过多传 rtc JSON 获得效果。

核对依据还包括本机 FunASR 镜像的 `/workspace/FunASR/runtime/docs/websocket_protocol_zh.md` 与 `websocket/bin/websocket-server-2pass.cpp`（2026-12-06 只读核对）；它们不属于仓库源码，镜像升级后需要重新验证，不将其所有可选参数视为 AvaStack 接口承诺。

### 消息二：PCM 二进制块

| 参数/性质 | 类型/范围 | 来源与解释 |
| --- | --- | --- |
| 每个样本 | 有符号 int16，-32768–32767，小端字节序 | 浏览器音频帧经 PyAV 重采样后转换；每样本 2 字节 |
| 声道 | 固定 1 | AudioResampler(layout=mono) |
| 采样率 | 固定 16000 Hz | AudioResampler(rate=16000)，每秒 32000 字节 |
| message body | bytes，非空块长度通常为偶数 | AudioInput.asr_audio_queue 消费并聚合；不要 UTF-8 解码或追加 JSON 字段 |
| 时长计算 | 字节数/(16000*2) 秒 | 1920 字节=60 ms；480000 字节=15 秒音频量 |
| 时序 | 配置 → 多个二进制块 → 结束 JSON | 不将音频分块数等同模型 chunk_size 中的单位 |

### 消息三：结束 JSON

```json
{"is_speaking":false,"is_end":true}
```

| 字段 | 类型/来源 | 意义和真实消费 |
| --- | --- | --- |
| is_speaking | boolean，固定 false，sender 读到 None 后产生 | 当前 C++ 服务端将其作为输入结束，触发最终解码 |
| is_end | boolean，固定 true，同上 | Studio 发送的附加结束标记；当前 C++ 实现未消费此键，不应单独依赖它结束输入 |

当前镜像还识别 is_finished=true，但 Studio 未发送；这是服务实现细节，不是浏览器 API 字段。仅在会话或输入关闭时发送结束指令。

### 消息四：服务端识别结果

```json
{"index":0,"slice_type":2,"mode":"2pass-offline","text":"你好","is_final":false}
```

| 字段 | 类型 | Studio 用法 |
| --- | --- | --- |
| index | integer | 语音分段索引；低于当前索引的结果忽略 |
| slice_type | integer | 0、1 更新在线预览；2 提交最终文本 |
| text | string | 去除首尾空白；空文本忽略 |
| start_time / end_time | integer，可选，毫秒 | 在有在线预览且时间戳有效时计算分段时长 |
| is_final | boolean | true 表示连接终止结果，仅在已发送 EOF 后完成关闭 |
| error | 可选 | 非空即识别失败 |
| mode / wav_name | string，可选 | 兼容字段；分轮由 index 和 slice_type 决定 |

新分段出现后可中断旧回复；同一分段最终文本只提交一次。收到 EOF 后等待 is_final=true，超时或连接提前关闭结束 ASR 输入。纯在线结果未完成时，Turn 超时会解除 Future 等待并记录 asr_no_speech。

## 3. LLM HTTP JSON 与 SSE

### 请求

功能：将当前 ASR 终稿转换为回复文本。POST `{LLM_BASE_URL}/chat/completions`；URL 前缀、model 和密钥来自部署配置，其余主要请求字段由适配器固定。75 秒共享 HTTP 总超时，失败不自动重试。

| 字段/头 | 位置、类型、范围 | 来源与含义 |
| --- | --- | --- |
| Content-Type | HTTP 头/application/json | aiohttp json 参数生成 |
| Authorization | 头/string，可省 | llm_key 非空时 Bearer + 从挂载文件读取的 key；浏览器不提供 |
| model | JSON/string，必须被目标服务识别 | LLM_MODEL；基础默认 qwen-plus，本地覆盖 qwen2.5-0.5b-instruct |
| stream | JSON/boolean，固定 true | _reply_chunks 写入，要求返回 SSE |
| max_tokens | JSON/integer，固定 120 | 请求上游输出 token 上限，不是汉字长度上限；服务仍可进一步限制 |
| messages | JSON/array，固定两项 | 每轮重建，不自动携带历史 |
| messages[0].role | string/system | 固定角色 |
| messages[0].content | string | 固定“请用简短、自然的中文回答。” |
| messages[1].role | string/user | 固定角色 |
| messages[1].content | string | recognize 的离线拼接终稿，无额外请求字符长度上限校验；受服务 Body 限制 |

### SSE 每个字段与处理

| 项 | 格式/范围 | 来源与作用 |
| --- | --- | --- |
| Content-Type | 目标应为 text/event-stream | 模型服务响应；Studio 当前不强制检查响应头，而按内容解析 |
| data: 行 | UTF-8，一行一个 JSON 数据对象 | Studio 按流逐行 strip 后解析；忽略非 data 行，不支持通用多行 data 拼装 |
| choices | array，可空/缺失 | 模型结果；Studio 只取首项，空则本事件无文本 |
| choices[0].delta | object，缺失用 {} | 增量内容容器；不是非流式 message |
| choices[0].delta.content | string，可空/缺失 | 增量回复；非空时更新 preview 并 yield；首个非空记录 llm.first_token |
| error | JSON 可选真值字段 | 出现非空即 llm_returned_error；即使 HTTP 200 也可能失败 |
| data: [DONE] | 精确的结束行 | 退出读取；若无 DONE 但正常 EOF 且已有非空白文本，当前实现也接受 |
| finish_reason/id/model/usage 等 | 上游可返回，但本项目忽略 | 不进入模型调用返回值或 trace，没有 token 用量字段 |

完整 reply 收集所有 content 后 strip；如果全程没有非空白文本则 llm_empty_response。分句模式按标点/48 字符规则送句子队列。一个 SSE content 可能含多个 token，llm.first_token 是事件命名，不是精确 tokenizer 计数。

### 本地 Qwen 的额外约束

| 项目 | 服务器实际限制/来源 |
| --- | --- |
| 路由 | GET /healthz；POST /v1/chat/completions，其余 404 JSON error=not_found |
| model | 必须等于模型常量 qwen2.5-0.5b-instruct |
| stream | 必须为真值，当前不做严格 boolean 类型校验；建议传 true |
| Content-Length | 必须可解析且 1–16384 字节；不支持以未知长度替代 |
| messages | 非空 list，每项 dict，role 为 system/user/assistant，content 为 str；不要求各项 content 非空 |
| max_tokens | 缺省 32；int 转换后 max(1, value)，再 min(32, value)；负数不报错而变 1，过大压到 32 |
| 生成参数 | do_sample=false；首项 system 追加简短单句要求；不是每次都保证恰好二十字 |
| 并发 | 一个非阻塞推理锁；忙返回 503 {"error":"busy"}，不在此排队 |
| 校验错误 | 400 {"error":"invalid_request"}；未完整覆盖所有畸形输入异常，不能假设任意非法 JSON 都统一 400 |
| SSE 错误 | model_generate_failed / model_timeout；SSE 建立后不会改为另一个 HTTP 状态 |
| 健康响应 | {"model":"qwen2.5-0.5b-instruct","ready":true}；来自常量和已加载模型的服务处理函数 |

## 4. TTS 表单与 PCM

**功能**：把完整回复或分句文本合成为语音。POST `{TTS_URL}/inference_sft`；无需 session/turn 字段。三个内置引擎共享 request.post() 表单适配；默认发送 application/x-www-form-urlencoded，非 JSON。

| 参数 | 位置/类型/必需/范围 | 含义和来源 |
| --- | --- | --- |
| tts_text | form/string/必需，strip 后 1–240 个 Python 字符 | Studio 从完整 reply 或 sentence 队列取值；不是输入 ASR 文本直接播放 |
| spk_id | form/string/必需，必须属于允许集合 | Settings.tts_speaker → TTS_SPEAKER；没有由服务端自动猜音色 |
| 其他字段 | 无已定义效果 | 共享接口只取以上两项，不把额外 JSON 参数传给模型 |

MeloTTS 集合为 {ZH}；MOSS 为 {ZH, MOSS_VOICE}，默认 Junhao；Kokoro 为 {ZH, KOKORO_VOICE}，默认 zf_001。后两者 ZH 是当前配置音色的别名，提交不同允许标识不会动态加载不同模型。URL 根地址来自配置；不从 spk_id 推导引擎。

| 响应/限制 | 具体内容和来源 |
| --- | --- |
| 成功 | 200 application/octet-stream，bytes 为 mono s16le / 22050 Hz / 无头 PCM |
| 字节范围 | 样本 int16，小端，每样本 2 字节；服务完整合成后返回，不是 WAV 文件 |
| Studio 校验 | 非空、字节数为偶数、累计量不超 sample_rate*2*tts_max_audio_seconds |
| 采样率来源 | 服务 to_pcm 固定 RATE=22050；Studio 由 TTS_SAMPLE_RATE 解释，不从 Content-Type 获取采样率 |
| 输出时长 | Studio 默认每请求最多 15 秒，配置 1–60；Kokoro Demo 覆盖为 60；分句总长不等同每句上限 |
| 接收块 | iter_chunked(4096) 每次最多 4096 字节；HTTP 块边界没有词/句/音素含义 |
| Body 上限 | TTS 公共应用 16 KiB，超限框架 413；不是 240 字符替代字节限制 |
| 参数错误 | 400 纯文本 Provide up to 240 characters and ... |
| 合成错误 | 仅配置的 synthesis_errors 转为 422 纯文本；其余可 500 |
| 缓存 | Studio 按完整文本键缓存 bytes，命中可直接触发回调，不再请求 TTS |
| 健康 | GET /healthz；ready=true、engine=引擎标识、sample_rate=22050，加引擎指定字段 |

业务方应根据 2xx 决定是否把 Body 当 PCM；不要把错误文本按音频播放。更换引擎必须同时设置 URL、允许音色和实际输出采样率；服务没有 HTTP 音色列表接口。

### TTS 健康响应逐引擎字段

| 字段 | 类型/取值/来源 | 哪些服务出现、含义 |
| --- | --- | --- |
| ready | boolean，固定 true | 三者均返回，create_tts_app.health 写入；模型已在应用创建前加载，仍不能保证每次推理成功 |
| engine | string，服务创建时传入 | Melo=melotts；MOSS=mosstts-nano-onnx；Kokoro=kokoro-82m-v1.1-zh |
| sample_rate | int，固定 22050 Hz | 共享 RATE，表示 HTTP PCM 输出率，不是各引擎内部原始率 |
| voice | string，MOSS_VOICE/KOKORO_VOICE | MOSS 默认 Junhao、Kokoro 默认 zf_001；Melo 不返回此键 |
| sample_mode | string，MOSS_SAMPLE_MODE 原始配置字符串，默认 fixed | 仅 MOSS，表示配置意图，运行时还会将值规范化为 greedy/fixed/full；未知值回退，不能仅凭此健康字段证明实际模式；不是 /inference_sft 的可传参数 |

Melo 自身拒绝非有限样本、空输出或超过 15 秒的输出；MOSS 临时 WAV 必须 16 位、1或2声道，混为单声道后转 22050，限制 15 秒；Kokoro 内部 24000 Hz，限制 60 秒再重采样到 22050。服务约束和 Studio 接收约束同时生效，不以其中较宽的一个替代另一个。

## 5. Renderer

### 实时 WebSocket

Studio 连到 `/stream` 后发送 16 kHz 单声道 s16le PCM，每条二进制消息 640 字节（20 ms）。每条响应包含 4 字节大端序号（从 0 开始）、1280 字节原样 PCM 以及一张 JPEG。客户端发送文本 `end` 可刷出剩余完整配对，Renderer 返回文本 `done`。对话连接使用 `/stream?reply=1`。OpenVINO Renderer 的 `GET /idle` 返回待机 JPEG。

### 兼容批量 WAV 与 MP4

**功能**：将整轮合成语音与部署的人像生成口型视频；RENDER_URL 非空才启用。POST `{RENDER_URL}/render`，当前没有异步 job ID、进度查询、取消渲染或分段输出接口。

| 请求项 | 类型/范围 | 含义和来源 |
| --- | --- | --- |
| Content-Type | 头/audio/wav | ModelClients.renderer.render 固定发送；服务按 media type 校验，否则 415 expected_wav |
| Content-Length | 头/可解析十进制整数，44–2000000 字节 | aiohttp 根据已包装 WAV 生成；不是样本数；不可解析 400，长度不符 413 |
| WAV channels | 整数，必须 1 | ModelClients 固定单声道，服务 wav.getnchannels 校验 |
| WAV sample width | 整数，必须 2 字节 | ModelClients 固定 16 位，服务 getsampwidth 校验 |
| WAV sample rate | Hz，Studio 配置允许 16000/22050/24000/32000/44100/48000 | 来自 TTS_SAMPLE_RATE，实际 PCM 必须一致；Renderer 本身未在代码里限定同一枚举 |
| WAV frames | int，0 < nframes <= framerate*15 | 由 PCM 样本量产生；服务限最长 15 秒，Studio TTS 配到 60 不会绕过 |
| WAV 内容 | 完整文件 bytes，含 RIFF/WAVE 头 | wave.writeframes(pcm) 生成；不是 multipart，也没有 tts_text/spk_id |
| 形象/权重 | 不在请求中 | WAV2LIP_SCRIPT/CHECKPOINT/FACE 部署路径和运行时决定，不允许 Body 选择任意文件 |

响应 200 video/mp4，带 Content-Length，为完整 MP4；大小为 1 字节至 32 MiB（含上限）。Studio 自己再限累计接收 32 MiB，解码第一视频流，fps 在 1–60（缺省 25），每帧转 480×270 yuv420p，最多读取约 fps*15+2 帧。播放音频使用原 TTS PCM，不取 MP4 音轨；外部视频到尾后保持末帧。

错误：415 expected_wav；400 invalid_length；413 invalid_audio_size；422 invalid_wav/invalid_pcm；503 renderer_unavailable/runtime_start_failed；504 render_timeout；502 render_failed；路径 404 not_found。均为 JSON {"error":"..."}。忙或未就绪统一 503，实际推理并发 1；子进程最长 60 秒，超时杀进程组；连接读超时 10 秒；Studio 外层 HTTP 总超时 75 秒。

GET /healthz 无参数，检查脚本/权重/形象文件和 ffmpeg 存在，200 {"ready":true} 或 503 {"ready":false}；文件存在不等于已完成一次推理成功。

## 6. WebRTC SDP、ICE、DTLS 与媒体参数

### 谁生成、在哪交换

SDP 是浏览器和 aiortc 生成的协商文本，通过 rtc 的 sdp 字段交换。客户端配置编码偏好后由浏览器生成 Offer，不手工复制 PT、SSRC 或证书指纹。Studio 读取实际 Offer 选择可用能力，Answer 再由客户端应用。当前完整 SDP 交换，无独立 trickle ICE 路由。

| SDP 字段/属性 | 类型/典型值或范围 | 含义、来源和使用 |
| --- | --- | --- |
| m=audio / m=video | 媒体行；端口/协议/PT 列表 | 浏览器 transceiver 生成；Studio 至少要求两个种类 |
| a=sendrecv / recvonly | 枚举方向 | 浏览器上行麦克风，音频双向；视频只接收；Answer 按对端和新增轨协商 |
| a=mid | string，单会话媒体标识 | 浏览器生成；RTC 扩展用它匹配 remote media 与 transceiver，不是 session ID |
| a=group:BUNDLE | mid 列表 | 由媒体引擎协商复用传输，不能假设每轨必有不同端口 |
| a=rtcp-mux | 标记 | RTP/RTCP 复用能力，实际由双方协商；抓包合成端口不等于真实 mux 结果 |
| a=rtpmap | PT + 编码名/时钟/声道 | 浏览器能力和 aiortc 生成；Opus/PCMA、VP8/H264 等按当前协商，动态 PT 不写死 |
| a=fmtp | 依编码的键值参数 | Opus useinbandfec=1 表示接收 FEC 偏好；H264 参数/RTX apt/RED PT 列表从真实 SDP 取 |
| a=rtcp-fb | PT + nack/pli/fir/remb/transport-cc 等 | 反馈能力声明，不等于已经收到反馈或修复成功 |
| a=extmap | ID + URI | 扩展 ID 与语义映射；MID/TWCC 等由真实 SDP 决定，本项目不要求固定 ID |
| a=ssrc | uint32 + CNAME 等属性 | 每媒体流标识由媒体栈生成；重建连接可改变，不能替代业务 session |
| a=ssrc-group:FID | 主 SSRC/RTX SSRC 关联 | 用于 RTX 识别和重传；取真实协商 |
| a=ssrc-group:FEC-FR | 主 SSRC/FlexFEC SSRC 关联 | ExtendedMedia.answer 在启用 FlexFEC 时补入独立 FEC SSRC |
| a=ice-ufrag / ice-pwd | string，媒体栈生成 | ICE 连通性检查凭据，不是 GET ice 返回的 TURN 用户名/密码 |
| a=candidate | foundation/component/protocol/priority/address/port/typ 等 | ICE 收集所得候选；地址端口随网络变化，不能从 HTTP BASE 推导 |
| a=fingerprint | 算法+证书哈希字符串 | DTLS 证书身份绑定，由浏览器/aiortc 生成，不使用 LLM API key |
| a=setup | DTLS 角色协商值 | 媒体栈选择 active/passive 等角色，业务层不自行指定 |
| a=end-of-candidates | 可选标记 | 本次候选收集完成的 SDP 信息；项目另等待 gathering complete 后提交 |

以上说明本项目使用字段的含义；完整合法 SDP 的语法校验、证书生成和 ICE/DTLS 报文构造交给浏览器与 aiortc，不由业务 API 拼装。配置修改后必须重新协商，不通过 trace 更新。

### ICE 与 TURN 配置

| 字段 | 类型/来源/范围 | 用途 |
| --- | --- | --- |
| TURN_URL | string，部署方提供 turn: URI | 浏览器可达地址；缺失则 iceServers=[]，没有额外自动 STUN 配置 |
| STUDIO_SERVER_TURN_URL | string/未设置 | 未设置复用 TURN_URL；空字符串禁用 Studio 一侧 TURN；非空为其可达地址 |
| username/credential | GET ice 响应 | 一小时 HMAC-SHA1 限时凭据；服务端内部生成用途尾缀 server，浏览器为 browser |
| turn_secret | 文件字符串，strip 后值 | 与 coturn static-auth-secret 一致；不是 API 对外响应字段 |
| realm | coturn 配置字符串 | TURN 认证域；示例 turn.example.com，部署方替换 |
| listening-port | coturn 整数，示例 3478 | 必须与公布 TURN URI/防火墙一致 |
| min-port/max-port | coturn 整数，示例 49160/49260 | 中继分配范围，由部署配置；不是 Studio 业务端口 |
| external-ip | coturn 可选映射 | NAT 后公网/私网地址，部署方提供，Studio 不计算 |

TURN 解决可达性，RTP 纠错解决丢包；开启 FEC 不会自动启动 coturn。DTLS-SRTP 的密钥由媒体握手产生，不在 HTTP API 返回；明文抓包在媒体栈内取样，不可把抓包明文直接发给远程 SRTP 端口。

## 7. RTP、RTCP、RED、FEC、TWCC 字段

此节供替换 RTC 模块、分析诊断包或排查互通；普通业务客户端直接使用 WebRTC 栈，不通过 HTTP 提交这些二进制字段。范围区分线格式位宽和本项目额外限制，PT/SSRC/扩展 ID 均从本连接协商取得。

### RTP 公共字段与负载

| 字段 | 类型/范围 | 来源与意义 |
| --- | --- | --- |
| version | 2 位，当前要求 2 | 媒体栈/打包器，FEC 输入也检查版本 |
| payload_type | 7 位，0–127 | SDP rtpmap 中的编码/RED/FEC/RTX PT；不是音色或业务类型 |
| sequence_number | uint16，0–65535 回绕 | 发送方逐包序号；恢复和重传按 SSRC/序号关联；ULPFEC 带内插入会影响线路序号 |
| timestamp | uint32，回绕 | 编码时钟单位；视频 90000 Hz，音频按协商 RTP 编码，不等于内部 PCM 总是 22050 |
| ssrc | uint32 | RTP 流来源标识；FlexFEC 另生成不同于主/RTX 的 SSRC |
| marker | 1 位 | 对视频本实现用于识别完整帧末尾并决定 FEC 插入，不能统一解释为“语音结束” |
| extensions.mid | string，对应 SDP mid | 标识 BUNDLE 中媒体流 |
| extensions.transport_sequence_number | uint16，回绕 | TWCC 的 transport 级序号，跨相关媒体包分配，不等同 RTP sequence_number |
| payload | bytes，取决编码/PT | Opus/PCMA/VP8/H264 或 RED/FEC/RTX 包封装内容；不是 TTS 裸 PCM |
| RTX original sequence | payload 前 2 字节 uint16 | 重传所对应原线路序号；RTX 的 PT/SSRC 及 apt 由协商决定 |

StudioTrack 音频内部 s16 PCM 会被 aiortc 编成协商编码，不能把其采样率直接当作 Opus RTP 时钟。FEC 保护前视频包按需要分片，主负载目标上限 1100 字节以预留修复头；它不是整个 UDP 包绝对上限。

### RED 字段与项目限制

实现、触发顺序及第3/195包的逐字段识别见 [音频弱网恢复与抓包识别](testing.md#音频弱网恢复)。该文另含PLC本地补偿和真实NACK/RTX验证，避免将冗余、重传与补偿混为一类。

| 字段 | 类型/范围 | 来源与含义 |
| --- | --- | --- |
| primary_pt / primary payload | PT 0–127、bytes | 当前主媒体编码包；red_pack 最后写入主块 |
| redundant PT | 7 位 PT | 旧媒体包原 PT，不是外层 RED PT |
| timestamp offset | 14 位；打包仅接受 1–16383 | 当前 RTP timestamp 减历史 timestamp；单位为编码时钟，不是 ms |
| block length | 10 位；最多 1023 字节 | 冗余媒体块长度，超过时 red_pack 跳过该历史块 |
| F bit | 1 位 | 还有后续块头的标志，由 red_pack 生成 |
| previous | 内部元组列表 (pt, offset, bytes) | 当前音频保存上一包用于一阶冗余；video RED 可承载主视频或 ULPFEC |
| 解包块数 | 最多 8 个冗余头 | red_unpack 额外限制；截断或过多块抛 ValueError |

恢复音频时按时间戳、媒体时长、已知序号和 padding 推算原序号；信息不足不能恢复，不把冗余块盲目视为 sequence-1。

### ULPFEC / FlexFEC 参数

| 项 | 当前范围/来源 | 意义 |
| --- | --- | --- |
| protected packets | 内部原始 RTP bytes 列表，1–48 个 | parity 输入；每包 12–1500 字节，版本 2 |
| base sequence | uint16 | 第一保护包序号；掩码位表示相对回绕偏移 |
| protection window | 最大序号偏移 <48 | fec_pack 额外限制，不是全协议所有形式的承诺 |
| recovery header/body | XOR 得到 bytes | 恢复包头有关字段、长度和头后字节；不等于复制一个完整原包 |
| ULPFEC mask | 16 或 48 位 | 根据窗口跨度选长度；当前单层完整包保护 |
| FlexFEC protected SSRC count | 固定 1 | 仅 flexfec-03 单保护 SSRC，其他形式解包拒绝 |
| FlexFEC repair SSRC | 非零随机 uint32，避免与主/RTX 冲突 | Context 创建；Answer FEC-FR 绑定 |
| FlexFEC mask | 2/4/8 字节递进 | 由偏移范围和终止位编码；解包要求掩码终止且有保护序号 |
| repair body | 解包最多 1488 字节 | FEC payload 的恢复体限制 |
| 发送成组 | 累积至少 4 包并到视频 marker 才生成 | group 最多保留 32 个；以每 4 包窗口生成校验 |
| 高丢包策略 | max(peer_loss, TWCC last_loss)>=0.08 | 每窗口改用交织两行校验，增加冗余，不保证所有连续丢包可恢复 |
| 历史媒体/方程 | FecCache 最多 512 原包、48 待解方程 | 内存边界；方程恰缺一个原包才可求解，恢复后可迭代解其他方程 |

### RTCP 与 TWCC

| 字段/参数 | 类型/范围/来源 | 意义 |
| --- | --- | --- |
| RTCP version/length | version=2，length 为 32 位字单位减 1 | rtcp_parts 按长度拆复合包；截断/版本错抛 ValueError |
| NACK | 接收端反馈序号 | 请求重传，发送端按历史/RTX 处理；历史被淘汰就无法恢复 |
| PLI/FIR | 接收端关键帧请求 | 触发编码器下一关键帧；FIR 还需实际协商，不承诺每条请求立即产出完整可解码画面 |
| REMB / receiver loss | 接收端反馈估计 | 可用于原生编码器/冗余策略，不是浏览器选择的模拟 percent |
| TWCC RTCP PT/FMT | 205 / 15 | feedback_pack 构造，feedback_unpack 校验 |
| sender SSRC | uint32，report(sender) 调用者提供 | 报告发送者标识；生成包中的媒体 SSRC 当前写 0 |
| base / end | uint16，半开区间 [base,end) | 反馈窗口起止，由接收序号历史推导，支持回绕 |
| packet status count | 打包 1–512，解包上限 4096 | 覆盖多少 transport 序号，不等同收到包数 |
| reference time | 24 位，单位 64 ms | 用首个到达时间量化生成 |
| receive delta | 250 微秒单位 | 非负 0–255 用小差值字节，否则 int16 -32768–32767；超范围打包失败 |
| status symbol | 0=未收到，1=小差值，2=大/有符号差值；3 拒绝 | 解包得 (sequence, arrival_time或None) |
| feedback packet count | uint8 回绕 | 每发报告递增，用于反馈去重 |
| 发送历史/去重缓存 | 4096 包/256 个反馈键 | TwccState 内部有界缓存 |
| 报告节拍 | 后台约 100 ms 检查一次，末尾 3 序号留给乱序 | 无有效窗口可能不发送；不等于每 100 ms 必有反馈 |
| target bitrate | 初始 1000000，限制 64000–3000000 bit/s | >=200 ms 才调整；丢包>10%或延迟趋势>15 ms 乘0.85，否则乘1.03，再设置实际支持 target_bitrate 的视频编码器 |

TWCC 的 loss 是已知发送历史对应反馈的缺失比例；target 不等于测得吞吐，也不保证编码器实际比特率精确等于目标。当前为简化 AIMD，非完整 GCC/pacer；实际配置、恢复和码率变化应结合诊断事件及媒体结果确认。

## 8. 对接时如何选择参数范围

1. 调用 Studio API：只使用外部文档公开字段和校验范围，session/turn 使用服务端返回值
2. 替换模型服务：必须满足本文当前固定请求值及适配器消费方式；支持更广协议不代表 Studio 会自动使用
3. 修改 RTC 模块：遵守实际 SDP 映射、线格式位宽及本项目更严格的缓存/包长/恢复限制
4. 不确定的服务能力：以目标版本实现和实测为准；“未校验上限”不表示任意值都正确，不能用省略校验代替能力约束

## 9. 真实交互验证

[2026-12-06完整媒体联调](reports/media-integration.md) 已记录实际WS、SSE、TTS及会话API交互。当前默认路径与本文一致；首音视频顺序和识别文本并非固定结果，未启用的条件路径不视为已实测。

## 项目术语表

项目主线：浏览器麦克风 → ASR识别 → LLM生成文字 → TTS合成音频 → WebRTC回传播放。Renderer可选，用于生成口型视频。

本文解释概念；接口取值和校验范围见 [接口文档索引](README.md)，实际弱网处理和抓包例子见 [音频弱网恢复](testing.md#音频弱网恢复)。

### 1. 业务处理与会话

| 术语 | 含义 | 本项目中的用途 |
| --- | --- | --- |
| ASR（Automatic Speech Recognition） | 自动语音识别，声音转文字 | FunASR返回在线预览和离线终稿 |
| VAD（Voice Activity Detection） | 语音活动检测，判断有声、静音和句尾 | Studio 按能量和时长判断开轮，FunASR 的 VAD 判断句尾 |
| LLM（Large Language Model） | 大语言模型，根据输入文字生成回复 | 当前适配Qwen或兼容聊天接口 |
| TTS（Text to Speech） | 文字转语音 | MeloTTS、MOSS、Kokoro通过统一表单接口返回PCM |
| Renderer | 渲染服务 | 配置后根据整轮音频生成口型视频；不配置则播放内置循环视频 |
| Studio | 项目的会话与媒体编排服务 | 接入浏览器，依次调用模型并回传音视频 |
| Provider / Adapter | 外部服务协议适配器 | Providers把WS/SSE/HTTP响应转换为文字、PCM和视频帧 |
| Session | 一次连接会话 | rtc创建并返回session；断开后结束，一个会话可有多轮 |
| Turn | 一轮用户输入及系统回复 | 每轮生成独立turn，保留阶段诊断 |
| Trace | 阶段跟踪与诊断快照 | 记录状态、预览、事件、耗时和错误；不是音频文件 |
| 流式 / streaming | 结果尚未全部完成就逐步传递 | LLM使用SSE增量；分句流水逐句请求TTS，但当前单次TTS仍完成合成后返回 |
| 背压 / backpressure | 下游处理慢时限制上游积压 | 句子队列容量为2，满时生产任务等待 |

### 2. 音视频数据

| 术语 | 含义与注意点 |
| --- | --- |
| 采样 / sample | 某个时刻的音频数值，不是网络包 |
| PCM（Pulse Code Modulation） | 脉冲编码调制音频数据；本项目使用线性PCM样本 |
| 裸PCM | 只有样本数据，没有WAV文件头；必须事先知道采样率、位深、字节序和声道 |
| s16le | signed 16-bit little-endian，有符号16位整数、小端排列，每个样本2字节 |
| 采样率 / sample rate | 每秒每声道样本数，单位Hz；16000Hz即16000样本/秒 |
| mono / stereo | 单声道 / 双声道；样本字节量要乘声道数 |
| 码率 / bitrate | 每秒编码数据量，单位bit/s；不是采样率，也不是字节/秒 |
| Opus | 实时音频编码，可包含带内FEC并支持PLC |
| PCMA | G.711 A-law音频编码；本项目为接收端补充波形PLC |
| PCMU | G.711 μ-law音频编码，和PCMA不是同一种码律；不能把本项目PCMA PLC实现自动视为PCMU也支持 |
| VP8 / H264 | 视频压缩编码格式，需要双方协商支持 |
| 音频帧 | 一段待编码/解码或播放的音频样本，通常对应一定时长；不一定等于一个RTP包 |
| 视频帧 | 一张视频画面，可能拆成多个RTP包 |
| FPS | 每秒视频帧数，例如25fps |
| 关键帧 | 可作为后续解码起点的视频帧；参考链损坏时可请求新关键帧 |
| PTS（Presentation Timestamp） | 媒体帧的呈现时间戳，配合time_base使用，不是Unix时间 |
| WAV | 音频文件容器；本项目向Renderer提交含PCM及文件头的WAV |
| MP4 | 媒体文件容器；Renderer返回完整MP4，Studio解码其中视频 |
| 重采样 / resampling | 将音频转换到目标采样率；本项目上行统一转16kHz、单声道s16 |

例如：16kHz、单声道、s16le，1秒为16000×1×2=32000字节。RTP编码时钟也不能直接等同PCM输入率：Opus RTP时钟为48kHz，项目TTS输出PCM可为22050Hz。

### 3. 接口、连接与传输

| 术语 | 含义 | 本项目中的用途 |
| --- | --- | --- |
| HTTP API | 按URL发送请求、获得响应 | 创建会话、查询trace、控制录音和下载诊断 |
| JSON | 结构化文本数据格式 | 传送参数、状态和事件；不是音频编码 |
| WebSocket / WS | 一次连接上持续双向通信 | Studio向FunASR发PCM、接收识别结果 |
| SSE（Server-Sent Events） | HTTP响应中由服务端持续推送事件 | 接收LLM的增量文字；不能当成普通完整JSON响应 |
| WebRTC | 实时音视频通信技术集合 | 负责浏览器与Studio之间的连接、媒体编码、传输和安全 |
| 信令 / signaling | 协商建立媒体连接的控制消息 | 本项目用HTTP rtc接口交换SDP；信令本身不承载通话音视频 |
| SDP（Session Description Protocol） | 描述媒体能力与连接信息的文本 | 包含编码、PT映射、ICE、DTLS、反馈和纠错能力 |
| Offer / Answer | 发起方提出方案、对方返回协商结果 | 浏览器创建Offer，Studio返回Answer，再建立媒体连接 |
| ICE（Interactive Connectivity Establishment） | 收集候选地址并检查可用媒体路径 | 选择直连或中继；HTTP请求成功不代表ICE已连接 |
| Candidate | ICE候选地址及协议、优先级等信息 | 描述可能使用的媒体端点 |
| STUN | 地址发现与连通性检查协议 | 参与ICE检查和发现网络映射，不是模型服务 |
| TURN | 媒体中继服务 | 不能直连或强制relay时转发数据 |
| relay | 中继路径或候选类型 | 本项目可配置浏览器仅用TURN中继 |
| DTLS | 基于数据报的安全握手协议 | 验证媒体端身份并建立安全上下文 |
| RTP（Real-time Transport Protocol） | 传送编码音视频的数据包协议 | 载荷可以是Opus、VP8、RED、RTX或FEC等 |
| RTCP（RTP Control Protocol） | RTP配套控制协议 | 传送统计、丢包反馈、码率估计、关键帧请求等 |
| SRTP / SRTCP | 带加密、完整性保护的RTP / RTCP | WebRTC网络上传送的安全媒体与控制消息 |
| DTLS-SRTP | 使用DTLS协商SRTP密钥的机制 | 不通过HTTP API返回媒体加密密钥 |
| PCAPNG | 抓包文件格式 | 保存项目取样的明文媒体及合成IP/UDP封装，不是实际公网地址的原样抓包 |

### 4. 弱网、反馈与恢复

| 术语 | 含义与区别 |
| --- | --- |
| 丢包 / packet loss | 部分包未能按接收处理需要到达；要区分网络丢失、测试主动丢弃、迟到和诊断记录丢失 |
| 抖动 / jitter | 包到达间隔的波动；不是平均网络延迟 |
| 乱序 / reordering | 包到达顺序与发送序号顺序不同；不一定意味着真正丢失 |
| 抖动缓冲 / jitter buffer | 暂存、排序并等待迟到包，平衡连续播放与等待延迟 |
| RTT（Round-Trip Time） | 数据往返一次的延迟，影响请求重传能否及时返回 |
| RED（冗余编码） | 当前包附带历史编码音频；丢失旧包时可从冗余块恢复，不等待NACK |
| FEC（Forward Error Correction） | 前向纠错，提前带恢复信息，让接收端尝试修复丢失数据 |
| Opus带内FEC | 放在Opus编码载荷内部的恢复信息，没有独立RTP PT |
| LBRR（Low Bit-Rate Redundancy） | Opus中的低码率冗余信息；检测到LBRR能证明带恢复信息，不等于已执行恢复 |
| PLC（Packet Loss Concealment） | 丢包隐藏/补偿：本地生成替代声音减轻断音，不保证等于原音频，不产生专用网络包 |
| NACK（Negative Acknowledgement） | 丢包反馈：“这些序号没收到，请重传”；是请求，不是重传数据本身 |
| RTX（Retransmission） | 重传媒体包；有自己的序号，通过载荷中的OSN关联原包 |
| ULPFEC | 一种RTP前向纠错方案；本项目实现单层完整包保护，视频中与RED配合 |
| FlexFEC | 灵活前向纠错；本项目为flexfec-03单保护SSRC形式，不等于全部FlexFEC扩展都支持 |
| PLI（Picture Loss Indication） | 接收端请求生成关键帧，帮助恢复解码，不是指定序号重传 |
| FIR（Full Intra Request） | 明确请求完整帧内刷新，用于恢复视频解码 |
| TWCC（Transport-Wide Congestion Control） | 利用传输级序号反馈到达/丢失情况，辅助码率调整；不是NACK |
| REMB（Receiver Estimated Maximum Bitrate） | 接收端估计的可接受最大码率反馈；不代表实际吞吐精确等于该值 |
| DTX（Discontinuous Transmission） | 不连续发送，例如静音期间减少发送；时间戳间隔不能一律按丢包补偿 |
| LRU缓存 | 最近最少使用的条目优先淘汰 |
| underrun | 播放缓冲暂时不足；项目可补静音，和PLC根据历史解码状态补声音不同 |

核心区别：**RED/FEC提前带恢复信息；NACK/RTX在丢后请求重发；PLC在本地补声音；PLI/FIR请求新关键帧；TWCC/REMB反馈网络条件。**

### 5. 抓包与统计字段

| 字段/术语 | 含义 |
| --- | --- |
| Payload | 包的有效载荷，不含对应协议头；多层封装时须明确是哪一层 |
| PT（Payload Type） | RTP载荷类型编号，根据本次SDP解释；不同连接不能固定认为97总是RTX |
| SSRC | RTP流的来源标识；不是业务session，同一连接可有主媒体、RTX、FEC等不同SSRC |
| Sequence Number | RTP包序号，16位回绕；用于识别丢包、乱序和重复 |
| RTP Timestamp | 编码时钟时间戳，32位回绕；不是日期时间，也不是毫秒值 |
| MID | SDP中媒体段的标识，便于把包与音频/视频关联 |
| apt（Associated Payload Type） | 某RTX PT关联的原始媒体PT，由SDP提供 |
| FID | SDP中的主媒体SSRC和RTX SSRC关联 |
| OSN（Original Sequence Number） | RTX载荷前两字节的原包序号；RTX自身RTP序号通常与它不同 |
| PID / BLP | NACK的基础丢包序号 / 后续丢包位图，可能一次请求多个序号 |
| LBRR检测结果 | libopus检查当前Opus载荷是否包含带内冗余；TOC帧数和时长不能替代该检测 |
| fec_frames / plc_frames | 实际FEC恢复帧数 / 本地PLC补偿帧数，不是抓包包数 |
| packetsLost | 接收统计中的丢包估计；不能直接等同模拟percent或诊断dropped_records |
| manifest | 抓包清单，记录版本、取样点、合成端口、截断、写入异常和记录丢失 |
| synthetic | 表示抓包IP/UDP头为合成，用于诊断；本项目192.0.2.1/192.0.2.2不是实际公网地址 |

“包、帧、样本”是不同单位；“允许协商、携带冗余、实际恢复、实际呈现”也是不同证据层次。具体例子见 [第3/195包及NACK→RTX关联](testing.md#音频弱网恢复)。
