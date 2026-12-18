# 网络协议、模型消息与字段字典

本文按“字段含义、来源、范围、消费方式”描述当前集成，供 [外部 API](external-api.md) 与 [内部接口](module-interfaces.md) 引用。**固定值**指当前 Studio 实际发送值；**协议可能支持**不代表项目已经暴露为可配置参数；未校验的字段不虚构上限或默认值。

源码依据：[Studio 路由](../services/studio/api/app.py)、[ModelClients](../services/studio/providers/model_clients.py)、[配置](../services/studio/config.py)、[TTS 公共层](../services/common/tts/tts_common.py)、[Qwen](../services/qwen/server.py)、[Renderer](../services/renderer/service.py)、[RTC](../services/studio/rtc/)。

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

**功能**：Studio 通过 `ASR_URL` 获取在线预览和离线终稿。自动对话启用 `STUDIO_ASR_SESSION_STREAMING` 时按会话建连，收到离线分段再提交。其他对话按轮建连，原声直驱绕过 ASR。

| 项目 | 当前约定/来源 |
| --- | --- |
| URL | Settings.asr_url；正式 Compose 由 ASR_PORT 组成 ws://127.0.0.1:11095，Demo 容器地址 ws://funasr:10095 |
| WS 文本帧 | UTF-8 JSON 对象，用于配置、结束标记和识别结果 |
| WS 二进制帧 | 无音频文件头的 PCM，不是 JSON/Base64 |
| 单条接收消息上限 | Studio ws_connect 的 max_msg_size=256*1024 字节；不是全轮总量 |
| 音频输入全轮上限 | Turn 限 480000 字节=15 秒 16k/mono/s16le，另有录音墙钟计时器 |
| 发送聚合 | pending 至少 1920 字节即发送当前全部累计数据；末尾不足也发送，非固定每包恰好 1920 |
| 结束等待 | 发送队列读到 None、发完剩余 PCM 后发送结束 JSON。逐轮识别等待 8 秒，会话级连接关闭时等待 3 秒 |
| 正常关闭 | recognize 返回后 async with 关闭 WS；异常/取消会取消发送任务并关闭连接 |
| 重试/心跳 | 适配器未实现业务自动重试、业务心跳或跨 WS 恢复；不能无限等待业务终稿 |

### 消息一：开始配置 JSON

```json
{"mode":"2pass","wav_name":"fedcba9876543210fedcba9876543210","is_speaking":true,"wav_format":"pcm","audio_fs":16000,"chunk_size":[5,10,5],"chunk_interval":10,"itn":false}
```

| 字段 | 类型、Studio 实际值/必需性 | 含义与来源 | 范围及对接边界 |
| --- | --- | --- | --- |
| mode | string，固定 2pass | recognize 写死；启用在线识别并在句尾离线修正 | FunASR 还可有 offline/online，但 Studio 只按 2pass-online/offline 消费，不承诺改值可用 |
| wav_name | string，当前 turn ID 或 session ID | 逐轮连接用 turn ID，Demo 自动长连接用 session ID | Studio 固定 32 位小写十六进制；FunASR 一般作为标识回显，无业务方可配长度范围 |
| is_speaking | boolean，true | 表示开始/继续提供输入，由 recognize 生成 | 后续 false 是当前 C++ 服务端实际识别的输入结束条件 |
| wav_format | string，固定 pcm | 表明 Body 为裸 PCM；配合 Session 已转换的音频 | 当前实时部署只接 PCM，不发送 wav/mp3/mp4，不用带 WAV 头的字节替代 |
| audio_fs | integer，固定 16000，Hz | AudioInput.receive 重采样目标，ModelClients 同步写 16000 | 镜像协议文档列 8000/16000；项目输入固定 16000，其他采样率不是暴露选项 |
| chunk_size | array<int>，固定 [5,10,5] | 在线模型的左上下文、当前块、右上下文延迟配置；由 recognize 写死 | 镜像协议描述对应 300/600/300 ms；C++ 检查长度为 3 且第二项非 0，没有充分通用数值上界验证；本项目仅验证固定组合 |
| chunk_interval | integer，固定 10 | 随开始配置发送的兼容参数；通常用于某些客户端的分块发送节奏 | 当前 C++ websocket-server-2pass.cpp 未消费该键；Studio 实际发送节奏由 1920 字节聚合控制，不能据此声称网络块为 600 ms 或可调 |
| itn | boolean，固定 false | 是否启用逆文本归一化，例如数字文本格式转换；适配器写死关闭 | 镜像服务默认 true，但请求显式 false 覆盖；项目启动脚本 itn-dir 为空，也不能只改字段就保证服务具备 ITN 资源 |

上述字段没有通过 rtc/start 暴露给浏览器。业务方改 ASR 类型、chunk_size 或 itn 需要同步更改适配器和服务能力并验证，不能通过多传 rtc JSON 获得效果。

核对依据还包括本机 FunASR 镜像的 `/workspace/FunASR/runtime/docs/websocket_protocol_zh.md` 与 `websocket/bin/websocket-server-2pass.cpp`（2026-12-06 只读核对）；它们不属于仓库源码，镜像升级后需要重新验证，不将其所有可选参数视为 AvaStack 接口承诺。

### 消息二：PCM 二进制块

| 参数/性质 | 类型/范围 | 来源与解释 |
| --- | --- | --- |
| 每个样本 | 有符号 int16，-32768–32767，小端字节序 | 浏览器音频帧经 PyAV 重采样后转换；每样本 2 字节 |
| 声道 | 固定 1 | AudioResampler(layout=mono) |
| 采样率 | 固定 16000 Hz | AudioResampler(rate=16000)，每秒 32000 字节 |
| message body | bytes，非空块长度通常为偶数 | Turn.audio 消费并聚合；不要 UTF-8 解码或追加 JSON 字段 |
| 时长计算 | 字节数/(16000*2) 秒 | 1920 字节=60 ms；全轮 480000 字节=15 秒 |
| 时序 | 配置 → 多个二进制块 → 结束 JSON | 不将音频分块数等同模型 chunk_size 中的单位 |

### 消息三：结束 JSON

```json
{"is_speaking":false,"is_end":true}
```

| 字段 | 类型/来源 | 意义和真实消费 |
| --- | --- | --- |
| is_speaking | boolean，固定 false，sender 读到 None 后产生 | 当前 C++ 服务端将其作为输入结束，触发最终解码 |
| is_end | boolean，固定 true，同上 | Studio 发送的附加结束标记；当前 C++ 实现未消费此键，不应单独依赖它结束输入 |

当前镜像还识别 is_finished=true，但 Studio 未发送；这是服务实现细节，不是浏览器 API 字段。start/stop 只控制 Turn 队列，stop 不直接操作 WS。

### 消息四：服务端识别结果

```json
{"mode":"2pass-offline","wav_name":"fedcba9876543210fedcba9876543210","text":"你好","is_final":true}
```

| 字段 | 类型/范围/缺失处理 | 含义、来源与 Studio 使用方式 |
| --- | --- | --- |
| text | 期望 string；缺失/null/空字符串按空处理；无单独字符上限，受消息字节上限 | 模型识别文本；适配器 strip；在线段追加 partial，离线段追加 segments 并清掉 partial |
| mode | string；消费 2pass-online / 2pass-offline；缺失不匹配任何段 | 服务端区分在线预览与离线修正；只有离线段最终进入 LLM |
| wav_name | string，回显输入标识，可缺失 | 逐轮连接发送轮次 ID，会话级连接发送会话 ID。Studio 不使用回显字段分轮 |
| is_final | 约定 boolean；适配器按真值判断；缺失=false | 服务端认为当前结果为结束；仅在本地 stopping 已设置后参与终止判断 |
| is_end | 可选 boolean，按真值 | 可用于允许最终在线模式结束；当前 C++ 响应通常没有该键，不能要求总有 |
| error | 可选；非空/真值即失败 | Studio 的兼容失败分支，不保证当前 FunASR 对所有错误都输出结构化 error |
| timestamp | 可选 string，表示毫秒区间的 JSON 文本 | 模型具备时间戳时产生；Studio 当前忽略，不写入 trace 字幕时间轴 |
| stamp_sents | 可选 array，失败时镜像也可能输出空字符串 | 可含 text_seg/punc/start/end/ts_list；Studio 当前忽略，不承诺结构由本项目规范化 |

Demo 自动长连接用 `index` 对应语音分段，收到有文本的 `slice_type=2` 时提交本轮。音轨或会话断开时发送 `is_speaking=false`，等待 `is_final=true` 后关闭连接。

逐轮连接中，自动轮次收到带文本、`is_final=false` 的 `2pass-offline` 时结束输入，手动轮次则等手动结束或录音上限。发送结束指令后的最终判定为：

```text
stopping 已设置
AND is_final 为真
AND (is_end 为真 OR mode != "2pass-online")
```

满足判定后还要求 segments 至少一项：无离线文本则 asr_no_speech。WS 在最终标记前关闭为 asr_closed_before_final；error 非空为 asr_failed；超时通常记录 TimeoutError；JSON 无法解析/错误类型不会统一转换为 asr_failed。纯在线结果不足以替代离线终稿。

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

实现、触发顺序及第3/195包的逐字段识别见 [音频弱网恢复与抓包识别](audio-resilience.md)。该文另含PLC本地补偿和真实NACK/RTX验证，避免将冗余、重传与补偿混为一类。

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

[2026-12-06完整媒体联调](media-integration.md) 已记录实际WS、SSE、TTS及会话API交互。当前默认路径与本文一致；首音视频顺序和识别文本并非固定结果，未启用的条件路径不视为已实测。
