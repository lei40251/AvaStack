# 轮次快照、事件与诊断文件字典

本字典供 [外部 API](external-api.md) 和 [内部调用](module-interfaces.md) 共用，避免重复定义。依据 [diagnostics.py](../services/studio/diagnostics/trace.py)、[session.py](../services/studio/session/session.py)、[providers.py](../services/studio/providers/client.py)、[media.py](../services/studio/media/tracks.py) 与 [RTC 诊断](../services/studio/rtc/rtc_diagnostics.py)。

## 1. 基础轮次快照

**用途**：表示一轮输入、识别、生成、合成、渲染和播放的状态。start/stop 返回基础快照；trace 返回 live 快照再合并会话字段；下载 JSON 是保存时基础快照。它们不是完全相同的响应结构。

| 字段 | 类型/出现条件/范围 | 含义与生成方式 |
| --- | --- | --- |
| session | string，始终，32 位小写十六进制 | Session.id → Turn → Trace.session，标识连接 |
| turn | string，始终，同样格式 | Turn 创建时生成的 UUID → Trace.identifier，标识本轮 |
| status | string，始终，枚举见下表 | 由 Turn/Session 流程更新，不由客户端传入 |
| started_utc_ms | integer，始终，Unix 毫秒 | Trace 初始化读取 time.time_ns() // 1000000；可用于跨轮时间定位 |
| duration_ms | object，始终，可为空 | 仅有相关起止事件时填对应耗时，数值 number/ms，保留两位小数 |
| modules | object，始终 | 固定五个键 asr/llm/tts/render/media，每项含 state/elapsed_ms |
| slowest_completed_stage | string/null，始终 | 已完成 llm/tts/render/asr_tail 中耗时最大项；无候选 null |
| events | array，始终 | 事件对象按追加顺序保存，详见第 4 节 |
| rtp_delta | array，仅 media.rtp_start 和 media.rtp 都存在时 | 按 type/kind/ssrc 匹配两次统计得到计数差值，可为空 |
| asr_preview | string，仅 snapshot(live=true) | 已确认离线段+当前在线片段的末尾最多 500 字符；初始空字符串 |
| reply_preview | string，仅 snapshot(live=true) | LLM 增量累计的末尾最多 500 字符；初始空字符串 |

| status | 设置位置/语义 | 客户端下一步 |
| --- | --- | --- |
| recording | Trace 初始化；正在接收本轮输入，ASR 可已运行 | 手动模式可 stop，自动模式等待 VAD |
| processing | Turn.end；输入已结束，模型可能继续运行 | 继续查询；不能据此认为已有完整回复 |
| playing | Session.schedule；已安排 Playback | 可能与 LLM/TTS 重叠，继续等待 busy=false |
| complete | audio_done 后等待 150 ms、检查两种媒体首帧事件成功 | 等 saved_turn 指向本轮后下载 |
| failed | 捕获处理异常 | 从 failure.at/error 查看原因；HTTP trace 仍可 200 |
| cancelled | 任务取消或关闭时未完成 | 停止本轮 UI 等待；可能只有部分事件和耗时 |

complete/failed/cancelled 不保证保存动作已经结束，保存位于 process 的 finally。busy 也不从 status 推导，而是查看 job 是否 done。

## 2. 会话附加字段

对话模式的 GET trace 合并下列四项，无 turn 时不含轮次快照。会话级 FunASR 启用回声抑制时，还返回 `echo_suppressed_frames`。

| 字段 | 类型/初始值 | 来源/意义/边界 |
| --- | --- | --- |
| auto | boolean，创建时设置 | rtc JSON true 才为 true；同一 session 不变 |
| busy | boolean，初始 false | job is not None and not job.done()，包含录音和保存 |
| capture_ended | boolean，初始 false | 音频 receive 任务 finally 改 true；attach 新任务时重置 false |
| saved_turn | string/null，初始 null | 最近一次 trace.save 成功后设置；可能指上一轮，可能是 failed/cancelled 的轮次 |

### 直驱状态

直驱返回 `mode: "direct"` 和以下状态，按 40 ms 音画配对计数。重复画面按视频帧计数。

| 字段 | 含义 |
| --- | --- |
| `state` | 渲染流状态，包括 `waiting`、`connecting`、`streaming`、`recovering`、`failed`、`closed` |
| `pairs` / `buffered_pairs` | 已收到的渲染配对数 / 当前保留的时隙数 |
| `dropped_pairs` / `late_video_frames` | 被丢弃的渲染配对数 / 已回传的迟到视频帧数 |
| `held_video_frames` / `longest_video_hold` | 复用上一帧的次数 / 最长连续复用帧数 |
| `idle_input_pairs` / `input_ready` | 上行间断时补入的音频配对数 / 是否已连续收到至少 3 组真实输入配对 |

## 3. 阶段与耗时字段

### modules 每项的字段

| 字段 | 类型/范围 | 计算与含义 |
| --- | --- | --- |
| state | string | waiting：无 start；failed：最后 failure.at 等于此阶段；complete：已有完整耗时；running：有 start 且全轮处于 recording/processing/playing；stopped：已开始但轮次终结且无 end |
| elapsed_ms | number/null，毫秒 | 完成时 end-start；运行中 now-start；waiting/stopped 通常 null；failed 时有完整起止则可带已算出的耗时 |

失败阶段优先于 complete 判定；因此 state=failed 不代表 elapsed_ms 必定 null。各阶段不是串行进度条：分句模式 llm/tts/media 可同时进行，内置视频的 render 阶段也可能先于 TTS。

### duration_ms 每个键

| 键 | 公式：结束事件 - 开始事件 | 具体口径 |
| --- | --- | --- |
| asr | asr.end - asr.start | 含录音期间、上行推送及终稿等待，不只是录音结束后的 ASR 尾部 |
| llm | llm.end - llm.start | 收集增量的阶段耗时；分句路径可能受队列背压影响 |
| tts | tts.end - tts.start | 所有片段消费到结束的阶段耗时；分句时可包含等下一句 |
| render | render.end - render.start | 内置视频解码/复用或外部渲染与解码；不能直接视为 GPU 推理耗时 |
| media | media.end - media.start | 从安排播放到确认结束，含开播前 40 ms 及尾部 150 ms 等待 |
| after_input_to_asr | asr.end - input.end | 本地结束输入后到取得离线终稿 |
| after_voice_to_audio | media.audio_first_frame - input.last_voice | 自动模式最后有声输入帧到服务端首帧，包括静音检测等待 |
| after_input_to_audio | media.audio_first_frame - input.end | 本地结束输入后到服务端首个回复音频帧 |
| after_input_to_video | media.video_first_frame - input.end | 本地结束输入后到服务端首个回复视频帧 |

计算时同名事件取最后一次记录；无相应事件就缺失该键，不以 0 或 null 占位；手动模式通常没有 input.last_voice，因此可没有 after_voice_to_audio。首音频/视频事件没有固定先后，本次实测也观察到视频先于音频；不要要求after_input_to_video必定大于after_input_to_audio。数值基于相对单调时间，不包含后续编码、网络和扬声器播放；首音频帧在极端欠载时也可能含静音。

slowest_completed_stage 的 asr_tail 使用 after_input_to_asr；它不含 media 候选，也不表示已找到因果瓶颈。不要将重叠阶段耗时相加作为总延迟。

## 4. events 逐字段和事件目录

所有事件至少含：

| 字段 | 类型/范围 | 来源与含义 |
| --- | --- | --- |
| stage | string，调用点写入 | 下表事件名；这是事件名称，不只限五个模型阶段 |
| ms | number，毫秒，两位小数 | Trace.mark 调用时间减 Trace.started；input.last_voice 由缓存的有声时间直接追加 |
| 其他键 | 按事件定义，可缺失 | 不同事件的附加参数；客户端应按 stage 判断，允许未知扩展字段 |

input.last_voice 虽在 input.end 前才补入，ms 代表更早有声帧的时间；数组追加顺序不保证 ms 严格递增。未完成/失败路径缺少部分事件是正常情况。

| stage | 额外字段（类型/范围、来源） | 触发与含义 |
| --- | --- | --- |
| input.start | 无 | Trace 创建，表示本轮起点 |
| input.vad_start | 无 | 自动检测达到持续有声门槛，手动模式没有 |
| input.first_frame | input_rate:int，原轨 Hz | 首块写入 Turn；不是重采样后始终 16000 的实际数据率 |
| input.last_voice | 无 | 自动 VAD 最后有声块时间，从 Turn.last_voice_ms 补入 |
| input.end | reason:string；audio_ms:int=total//32 | 输入结束原因及累计 PCM 时长毫秒，含回填/静音 |
| asr.start | 无 | 调用 recognize 前 |
| asr.first_text | 无 | 收到第一个非空识别文本，可能只是在线预览 |
| asr.end | characters:int=len(text)，非负 | recognize 返回离线终稿后，字符数不是字节数 |
| llm.start | 无 | 开始 LLM；分句路径由 producer 自行记录 |
| llm.first_token | 无 | 第一个非空 content 增量，可能含多个模型 token |
| llm.end | characters:int，完整回复去首尾空白后长度 | 收齐增量；分句时尾句及 None 可能还没写完队列 |
| tts.start | 无 | 首次 TTS 合成前；分句为首个有音频句子 |
| tts.first_bytes | 无 | 第一次收到音频块或首段缓存命中；不代表浏览器已出声 |
| tts.cache_hit | 无 | synthesize 按完整文本命中 LRU；可能每句均有事件 |
| tts.end | bytes:int，非负 | 完整 PCM 字节数；分句时为各句累积总量 |
| render.start | 无 | 准备本轮视频前 |
| render.demo_video | cached:true 可选 | 无 Renderer：首次调用 Providers.render 不带 cached；Session 复用时带 true |
| render.first_bytes | 无 | 收到外部 MP4 首块；默认内置视频路径没有 |
| render.end | frames:int，视频帧数 | 视频已准备/解码完成 |
| media.start / media.scheduled | 无 | schedule 连续记录，播放 starts 实际安排在约 40 ms 后 |
| media.audio_first_frame | 无 | 音频轨首次读取本轮激活的 Playback |
| media.video_first_frame | 无 | 视频轨首次读取本轮激活的 Playback |
| media.end | underrun_frames:int>=0 | 播放确认结束；值来自音频轨缓冲不足而补静音的次数 |
| media.rtp_start | streams:array，见下表 | 本轮处理开始时从 pc.getStats 获取基线 |
| media.rtp | ice:string；streams:array | finally 中的最后统计，ice 来自 pc.iceConnectionState |
| failure | at:string；error:string | at 为捕获异常时阶段 asr/llm/tts/render/media；error 为 ProviderError 原因或异常类型名 |
| cancelled | at:string | 任务取消时当前阶段；close 补记时可为 media |
| reply.interrupted | segment:int | 旧轮被新语音分段打断，记录触发打断的 FunASR 分段序号 |

input.end.reason 当前来源包括 user、vad_silence、duration_limit、asr_backpressure、track_closed、capture_failed、failed、cancelled、session_closed；默认 user 是 stop 调用 Turn.end() 未传 reason 时使用。每轮只第一次 end 生效，后续原因不覆盖它。

### RTP streams 与 rtp_delta

| 字段 | 类型/范围 | 来源、单位与边界 |
| --- | --- | --- |
| type | string | aiortc 统计类型，如 inbound-rtp/outbound-rtp/remote-inbound-rtp；仅采集以 rtp 结尾的类型 |
| kind | string | aiortc 报告 audio/video；不是 HTTP 路由类型 |
| ssrc | int，32 位标识 | 对应流 SSRC，不是 session/turn；由媒体层生成或从对端解析 |
| packetsSent | int，可缺失 | aiortc 原始累计发送包数，delta 中为相同 type/kind/ssrc 前后差值 |
| packetsReceived | int，可缺失 | 累计接收包数，delta 计算同上 |
| packetsLost | int，可缺失 | aiortc 丢包估计；可随迟到包修正，不能假设 delta 永远非负 |
| jitter | number，可缺失，仅 streams 中 | aiortc 原样值，单位跟该 report/实现有关；本 API 未标准化为 ms，不直接当毫秒显示 |
| ice（media.rtp 事件） | string | aiortc ICE 状态，如 new/checking/completed/failed/closed；原样透传 |

`rtp_delta` 按结束快照顺序返回。前后快照需各有一条相同 type/kind/ssrc 的记录，且累计收发数未回退，否则仅保留三项标识。只有两端都有的计数才求差，缺失不表示零。迟到包修正导致的负 `packetsLost` 差值会保留。delta 不含 jitter。

aiortc 1.15.0 的 `remote-inbound-rtp` 使用 RTCP 报告发送者的 SSRC，音视频可共用该值。其 `packetsReceived` 是收到反馈时本地发包数减去对端报告的累计丢包数。反馈时间与轮次边界不一定对齐，不能直接用它和同轮 `outbound-rtp` 差值计算丢包率。旧文件可将两个事件的 streams 传给 `studio.diagnostics.rtp_delta` 重新计算。

## 5. 诊断 ZIP 中的文件

| 文件 | 产生位置与触发 | 解释 |
| --- | --- | --- |
| turns/<turn>.json | Trace.save，通常每轮结束或取消 | 第 1 节基础快照；没有转写预览、没有完整音频 |
| rtc/offer.sdp | offer 入口，RTC 诊断开启 | 客户端实际提交的 SDP 文本 |
| rtc/answer.sdp | 本地协商成功，RTC 诊断开启 | 最终 Answer SDP，含实际协商参数 |
| rtc/signaling.jsonl | RtcDiagnostics.event | 每行一个 JSON 事件，不等于轮次 events |
| rtc/media.pcapng | RtcDiagnostics.packet | 发送加密前/接收解密后明文 RTP/RTCP 的合成 IP 封装记录 |
| rtc/manifest.json | 后台 writer 收尾时写入 | 文件可信度、截断、异常、transport 信息 |

### signaling.jsonl 公共字段

| 字段 | 类型/来源 | 含义 |
| --- | --- | --- |
| utc_ns | int，time.time_ns | Unix 纳秒，可跨文件关联，注意系统时钟调整 |
| elapsed_ns | int，time.monotonic_ns - started | 从本会话诊断起点算的相对纳秒，不是轮次 ms |
| session | string | 当前 Session.id |
| event | string | 事件调用点提供，和轮次 events.stage 分开解析 |
| 附加字段 | 按事件，允许扩展 | 如 state、codec、SSRC、sequence、计数、错误；不是固定 schema 的统一响应 |

与接口有关的关键事件：sdp.saved 的 file/sha256 来自保存的 SDP；negotiation.error 的 error/detail 来自协商异常；audio.encoder.configured 的 codec/payload_type/peer_fec/fec/expected_packet_loss/encoder_opened 来自实际编码器配置；twcc.feedback.received 的 packets/loss/delay_trend_ms/target_bitrate/effective_bitrates 来自反馈计算；repair.summary、audio.decoder.summary、red.recovered 用于查实际恢复，不能只查“已配置”事件。

### manifest 字段

| 字段 | 类型/范围 | 来源和意义 |
| --- | --- | --- |
| session / aiortc | string | 会话 ID/运行时依赖版本 |
| started_utc_ns / closed_utc_ns | int，Unix ns | 诊断开始/写线程收尾时间 |
| synthetic | boolean=true | 抓包 IP 和 UDP 头为诊断合成，不是实际网络地址 |
| server / browser | string，固定 192.0.2.1 / 192.0.2.2 | 合成两端 IP |
| byte_limit | int，128*1024*1024 | writer 累计文件字节的停止阈值，不是 HTTP API 请求限制 |
| bytes_written | int>=0 | writer 统计的 SDP/JSONL/包记录累计量，不含所有文件头和 manifest 本身，不能等同目录总大小 |
| dropped_records | int>=0 | 诊断队列满时丢弃的记录数，不是网络丢包数 |
| truncated | boolean | 达到写入阈值后停止接收/写入后续记录；单条写入可能越过阈值 |
| error | string/null | writer 异常类型与详情；null 表示未记录异常，不保证媒体链路功能正常 |
| capture_points | object，tx/rx 字符串 | tx 为加密前发送尝试；rx 为 SRTP 认证解密后解析前 |
| transports | array | transport 标识、合成端口和流上下文；媒体包 comment 中的 transport 按此数组索引关联 |

manifest.transports 每项的字段如下，均由 RtcDiagnostics.attach/state_changed 生成：

| 字段 | 类型/范围与生成方式 | 含义 |
| --- | --- | --- |
| id | int，从0递增 | 此 writer 中 transport 索引，与包 comment 的 transport 相同 |
| rtp_ports | 两整数数组，[5004+4*id,6004+4*id] | 合成的 Studio/浏览器 RTP 端口，tx/rx 决定方向，不是实际公网端口 |
| rtcp_ports | 两整数数组，[5005+4*id,6005+4*id] | 合成 RTCP 端口 |
| selected_pairs | array，初始[] | ICE/DTLS状态事件触发时读取当前已提名候选对 |
| selected_pairs[].component | ICE component 标识 | 来自连接 _nominated 的键，用于区分 ICE component |
| selected_pairs[].local / remote | string | aiortc/aioice candidate 的字符串表示，记录实际候选；不承诺字符串是统一JSON子结构 |

包记录 comment 还含 utc_ns/elapsed_ns/session/transport/direction/kind/synthetic：direction为tx/rx，kind为rtp/rtcp，其余公共时间与标识同上。抓包打开了文件不代表已经收到 RTP。发送抓包代表发送尝试，模拟丢弃前记录可能仍在文件中，必须结合 signaling 的模拟事件判断。


## 6. RTC 事件名与字段产生位置全表

本表列出当前 RTC 模块中静态命名的 event/emit 调用，与第5节公共字段一起组成 signaling.jsonl 的完整记录。字段栏保留代码表达式来准确说明“从哪里取得”；它是**产生规则**，不是要求调用方发送的 JSON。相同事件可能来自多个分支，未执行分支的可选字段不保证出现。

字段解释：codec/mime 为编码类型；payload_type、red_pt/ulpfec_pt/flexfec_pt 为协商 PT；ssrc 为媒体流标识；sequence 为16位包序号；rtp_timestamp 为编码时钟时间；bytes 为字节数；frames/packets 为帧/包计数；loss 为0–1观测比例；bitrate 为bit/s；delay_trend_ms 为毫秒；error/detail/reason 为错误或分支原因；mid 为 SDP 媒体标识。标为 ** 的字典按下文共享计数定义展开。

| event | 额外字段的产生表达式 | 实现来源 |
| --- | --- | --- |
| audio.decoder.configured | capacity 为缓冲包数上限，reorder_packets 为预取包数减一。codec 为首选编码。opus_fec_available 要求启用接收 FEC 且已登记 Opus PT，fec 还要求首选编码是 Opus。仅启用乱序缓冲时两者均为 false。pcma_plc 表示 PCMA 补偿开关 | [opus_receive.py](../services/studio/rtc/opus_receive.py) |
| audio.decoder.error | error=str(error) | [opus_receive.py](../services/studio/rtc/opus_receive.py) |
| audio.decoder.summary | **stats | [opus_receive.py](../services/studio/rtc/opus_receive.py) |
| audio.encoder.configured | **fields | [codec_policy.py](../services/studio/rtc/codec_policy.py) |
| audio.fec.recovery | fec_frames=int(recover)；lost_packets=missing；next_sequence=encoded.sequence_number；plc_samples=plc_samples | [opus_receive.py](../services/studio/rtc/opus_receive.py) |
| audio.fec.reset | missing_packets=missing；reason='source_or_buffer_reset'；reason='timestamp_discontinuity_or_long_gap' | [opus_receive.py](../services/studio/rtc/opus_receive.py) |
| audio.pcma.plc | lost_packets=step - 1；plc_samples=gap | [pcma_receive.py](../services/studio/rtc/pcma_receive.py) |
| audio.pcma.reset | reason='long_gap_or_discontinuity' | [pcma_receive.py](../services/studio/rtc/pcma_receive.py) |
| capture.closed | dropped_records=self.dropped；truncated=self.truncated | [rtc_diagnostics.py](../services/studio/rtc/rtc_diagnostics.py) |
| capture.started | 无额外字段 | [rtc_diagnostics.py](../services/studio/rtc/rtc_diagnostics.py) |
| fec.recovered | fec='flexfec-03' if ctx.flex else 'ulpfec'；mid=ctx.t.mid；sequence=p.sequence_number | [extended_media.py](../services/studio/rtc/extended_media.py) |
| red.recovered | mid=ctx.t.mid；payload_sha256=hashlib.sha256(recovered.payload).hexdigest()；sequence=recovered.sequence_number；ssrc=recovered.ssrc | [extended_media.py](../services/studio/rtc/extended_media.py) |
| repair.negotiated | codec=self.primary.mimeType；flexfec_pt=self.flex.payloadType if self.flex else None；mid=t.mid；red_pt=self.red.payloadType if self.red else None；twcc=self.twcc；ulpfec_pt=self.ulp.payloadType if self.ulp else None | [extended_media.py](../services/studio/rtc/extended_media.py) |
| repair.packet.error | detail=str(error) | [extended_media.py](../services/studio/rtc/extended_media.py) |
| repair.summary | **ctx.stats；mid=ctx.t.mid | [extended_media.py](../services/studio/rtc/extended_media.py) |
| video.send.summary | 每条视频轨关闭时汇总分片等待、重传和恢复关键帧请求，按 mid 区分 | [video_send.py](../services/studio/rtc/video_send.py) |
| sdp.saved | file=name + '.sdp'；sha256=hashlib.sha256(text.encode()).hexdigest() | [rtc_diagnostics.py](../services/studio/rtc/rtc_diagnostics.py) |
| send.error | detail=str(exc)；error=type(exc).__name__；transport=identifier | [rtc_diagnostics.py](../services/studio/rtc/rtc_diagnostics.py) |
| transport.diagnostic | detail=message % args；transport=identifier | [rtc_diagnostics.py](../services/studio/rtc/rtc_diagnostics.py) |
| transports.attached | streams=[{'mid': t.mid, 'kind': t.kind, 'transport': self.transports[t.sender.transport]} for t in pc.getTransceivers()] | [rtc_diagnostics.py](../services/studio/rtc/rtc_diagnostics.py) |
| twcc.feedback.received | 视频调速采样，最多每 200 ms 一次。记录 packets、loss、delay_trend_ms、ack_bitrate、primary_bitrate、target_bitrate、effective_bitrates、state、video_budget | [twcc.py](../services/studio/rtc/twcc.py) |
| twcc.feedback.sent | bytes=len(report) | [extended_media.py](../services/studio/rtc/extended_media.py) |
| twcc.packet.error | detail=str(error) | [extended_media.py](../services/studio/rtc/extended_media.py) |
| video.encoder.bitrate | codec=self.primary.mimeType；encoded_bitrate=bitrate；mid=t.mid；target_bitrate=getattr(encoder, 'target_bitrate', None) | [extended_media.py](../services/studio/rtc/extended_media.py) |
| video.feedback | **fields；feedback=name；target_bitrate=getattr(encoder, 'target_bitrate', None) | [video_resilience.py](../services/studio/rtc/video_resilience.py) |

### 动态命名事件及字典展开

- 弱网模拟 prefix 为 audio.loss 或 video.loss，分别产生 .configured/.injected/.summary。configured 含 mode/percent/burst_length/burst_interval/seed/warmup_packets=50；injected 含 mode/codec/sequence/ssrc/rtp_timestamp/lbrr；summary 含 mode 和 seen_packets/dropped_packets/lbrr_packets/accepted_lbrr_packets
- RtcDiagnostics.watch 使用 connectionstatechange/iceconnectionstatechange/icegatheringstatechange 为 event，state 是 pc 对应状态字符串；transport 的 ice.statechange/dtls.statechange 还含 transport 索引与 selected_pairs
- repair.summary 的共享 stats：red_sent/red_received/red_recovered/fec_sent/fec_received/fec_recovered，均为本媒体 Context 累计非负包计数，初始0；不代表本轮独立差值
- video.send.summary 中 paced_packets 是实际执行等待的包数，pacing_ms 为累计等待毫秒，max_frame_wait_ms 为单帧累计等待最大值。调度可能超时，等待时间不等于端到端延迟。
- skipped_before_encode 为临时预算生效时在编码前跳过的源视频帧数。浏览器解码和呈现阶段的丢帧另计。
- twcc.feedback.received 的 packets 和 loss 按最近 600 ms 发送窗口去重计算，覆盖同一传输上的已匹配包。delay_trend_ms 为首尾两段相对时延中位数之差，正值表示排队可能增长。
- 码率单位均为 bit/s。ack_bitrate 是平滑后的传输层确认吞吐估计，含音频和修复流量，受发送需求限制。primary_bitrate 仅估算主视频发送量，包含未确认包。两者使用估计包长。video_budget 是临时主视频预算，0 表示未启用。target_bitrate 取首个视频编码器接受的目标，effective_bitrates 列出各编码器目标。video.encoder.bitrate 的 encoded_bitrate 记录编解码器配置值，实际发包量需另查 RTP。
- state 表示本次控制决策，hold 保持，congested 退让或限流，recover 恢复拥塞前目标，probe 有发送需求时尝试上调。受冷却时间和编码器上下限影响，决策不一定导致配置变化。
- retransmitted 为准许的重传尝试数。retry_expired 包括历史缺失、超龄或达到次数上限的请求，retry_duplicate 为冷却期内重复请求，retry_limited 为超出字节预算的请求。recovery_keyframes 只计本地为放弃的媒体包触发的关键帧请求，不代表接收端已成功解码。
- audio.decoder.summary 的 stats：fec_frames/plc_frames/plc_samples/decoded_packets/resets/errors，初始0，单位和内部解码接口一致；不等同网络丢包
- video.feedback 的 fields 至少含 ssrc；nack 时含 lost（序号数组），remb 时含 estimated_bitrate（bit/s）；feedback 为 nack/pli/fir/remb，target_bitrate 可能 null
- _stamp 自动附 utc_ns/elapsed_ns/session；event() 对任意可序列化 fields 透传，因此升级允许扩展字段。表外的 Offer/Answer/协商异常事件由 HTTP 入口产生，见第5节
