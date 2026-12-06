# 接口文档导航

接口文档按当前实现编写，分为以下文档；业务调用从外部 API 开始，字段定义通过链接共享，不重复复制。

| 文档 | 包含内容 |
| --- | --- |
| [项目术语表](glossary.md) | ASR/TTS、媒体格式、连接协议、RED/FEC/PLC、NACK/RTX及抓包统计的通俗解释 |
| [外部对接接口与参数](external-api.md) | 每个HTTP路由的功能、调用时机、路径/请求体/参数来源、响应、错误、后续动作；连接时序和调用示例 |
| [轮次与诊断字段字典](trace-schema.md) | trace/start/stop/下载JSON的差异、全部嵌套字段、阶段状态、耗时公式、轮次事件、RTP统计、ZIP文件与manifest |
| [网络协议与字段字典](protocol-reference.md) | rtc选项、ASR每条WS消息及每个字段、LLM JSON/SSE、TTS表单/PCM、Renderer WAV/MP4、SDP/ICE/TURN/DTLS、RTP/RTCP/RED/FEC/TWCC |
| [模块间接口与参数](module-interfaces.md) | 模块时序、内部方法功能、每个参数的对象/类型/来源/范围、返回值与副作用、错误、配置项、RTC/解码/缓存/共享TTS适配 |
| [音频弱网恢复与抓包识别](audio-resilience.md) | RED、Opus FEC、PLC的实现与触发，Wireshark字段识别，原抓包及NACK/RTX实际证据 |

- [完整媒体联调记录（2026-12-06）](media-integration.md)：实测场景、交互证据和未覆盖边界

## 按问题查找

- “项目里的缩写和术语分别是什么意思”：[项目术语表](glossary.md)

- “trace 是做什么的、session 从哪里来、怎么传、响应怎么看”：外部文档第2.6节的 GET trace 专项说明，再查诊断字典
- “start 和 rtc 是否创建同一个东西”：rtc 创建连接并返回session；start在已有session内创建一轮并返回turn
- “WebSocket chunk_size/chunk_interval/is_end 的来源、意义和范围”：网络协议字典第2节，明确区分Studio发送值与当前FunASR实际消费
- “模型服务替换要实现哪些字段”：网络协议字典第2–5节
- “进程内调用收到的是Session对象还是ID”：模块文档第1.2和第7节
- “耗时能否相加、哪个字段表示首声音”：诊断字典第3节
- “纠错选项等于真的恢复吗、PT/SSRC从哪里取”：网络协议字典第6–7节

- “RED/FEC/PLC怎么实现、如何在Wireshark辨认、为什么没有RTX”：[音频弱网专项说明](audio-resilience.md)

## 范围与阅读约定

- 范围是本项目公开HTTP路由、模块之间实际调用入口和当前使用的网络消息；第三方模型/协议的完整扩展API不自动成为项目支持能力
- “默认”会标明代码默认、Compose覆盖或目标服务默认；固定发送值不当作浏览器可配置参数
- “范围”区分显式校验、固定已验证组合、线格式位宽和依赖服务能力；代码未校验的值不虚构成已验证范围
- 实时快照、已保存快照、RTC日志是不同结构，不把示例中可缺失的字段当作必有
- 时序图拆为7张紧凑阶段图，图下提供与当前源码匹配的静态SVG预览；文档之外不变更运行服务、模型或业务实现

## 源码覆盖清单

此处计数为显式定义的 method/path，不重复计 aiohttp 自动 HEAD；相同TTS契约在三个独立服务中各自存在。

| 服务/边界 | 需覆盖的入口或消息 | 说明位置 |
| --- | --- | --- |
| Studio | 13个显式路由：/、/client.js、/healthz、/api/ice、/api/rtc、start、stop、trace、DELETE会话、turns列表、单轮下载、capture、capture.zip | 外部文档第2.6节，13路由对应12项说明，静态两路由合并 |
| MeloTTS / MOSS / Kokoro | 每个服务GET /healthz与POST /inference_sft，共6项 | 协议第4节逐字段和专属健康字段；内部第10节 |
| Qwen | GET /healthz、POST /v1/chat/completions，共2项 | 协议第3节及外部第3.2节 |
| Renderer | GET /healthz、POST /render，共2项 | 协议第5节及外部第3.4节 |
| FunASR | 每轮独立WS；开始JSON、PCM二进制、结束JSON、在线/离线/终稿结果 | 协议第2节；未另提供本项目HTTP健康路由 |
| Studio进程内 | 配置、HTTP生命周期、Session/Turn、Providers、Playback/Track、Trace、RTC安装和编解包 | 模块文档第7–10节 |
| 媒体线协议 | SDP、ICE/TURN、DTLS-SRTP、RTP/RTCP、RTX、RED、ULPFEC/FlexFEC、TWCC | 协议第6–7节，诊断字典用于解释实测记录 |

显式HTTP服务入口总计23项，WS边界另计。范围为本仓库服务与当前适配实际使用的字段；第三方服务其他扩展、推理引擎内部每一层计算算子不作为本项目网络接口。
