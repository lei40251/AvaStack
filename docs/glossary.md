# 项目术语表

项目主线：浏览器麦克风 → ASR识别 → LLM生成文字 → TTS合成音频 → WebRTC回传播放。Renderer可选，用于生成口型视频。

本文解释概念；接口取值和校验范围见 [接口文档索引](README.md)，实际弱网处理和抓包例子见 [音频弱网恢复](audio-resilience.md)。

## 1. 业务处理与会话

| 术语 | 含义 | 本项目中的用途 |
| --- | --- | --- |
| ASR（Automatic Speech Recognition） | 自动语音识别，声音转文字 | FunASR返回在线预览和离线终稿 |
| VAD（Voice Activity Detection） | 语音活动检测，判断有声、静音和句尾 | Studio自动分轮使用能量/时长判断；FunASR也有自身VAD模型，两者不是同一个组件 |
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

## 2. 音视频数据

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

## 3. 接口、连接与传输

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

## 4. 弱网、反馈与恢复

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

## 5. 抓包与统计字段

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

“包、帧、样本”是不同单位；“允许协商、携带冗余、实际恢复、实际呈现”也是不同证据层次。具体例子见 [第3/195包及NACK→RTX关联](audio-resilience.md)。
