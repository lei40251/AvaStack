# xavatar-studio

浏览器语音对话 Demo：Studio 使用 aiortc 处理 WebRTC，调用 FunASR、Qwen 和 TTS 完成识别、回复与音视频回传。默认播放内置循环视频，画面不随口型变化；真实口型渲染通过可选 Renderer 接入。

## 阅读导航

- [完整接口文档索引](docs/README.md)：逐接口用法、响应字段、内部方法及网络协议参数
- [模块间接口与参数](docs/module-interfaces.md)：模块调用、队列、PCM、播放缓冲与生命周期
- [外部对接接口与参数](docs/external-api.md)：客户端 API、模型服务协议、错误与调用示例

- [正式部署](#正式部署)：基础/云端、本机独立 Qwen、默认开关与环境变量
- [本机 Demo](#本机-demo)：三个 TTS 入口、模型和镜像准备
- [媒体链路与接口](#媒体链路与接口)：链路图、数据格式及进程内对接
- [弱网能力](#弱网能力)：实现位置、默认状态和协商条件
- [流式边界与延迟优化](#流式边界与延迟优化)：等待点、降延迟路径及测量口径
- [数据与网页导出](#数据与网页导出)：数据位置、轮次日志和可选抓包
- [验证与实测记录](#验证与实测记录)：测试入口及本机三轮结果
- [目录](#目录)：源码与本地资源位置

## 正式部署

`bin/studio` 使用 `compose.yaml`；它与当前 Demo 的区别是配置及存储方式，二者都由 Docker Compose 部署。基础配置使用 Linux host 网络，Studio `/data` 挂载宿主机 `state/studio/`，LLM 默认指向云端兼容接口。

### 基础部署与云端 LLM

以下是新部署模板；本机已启动的独立本地 Qwen 部署请使用下一节，不要直接切换为基础组合。

```bash
cp .env.example .env
mkdir -p secrets state/studio
# 先准备模型、所需密钥和 Compose 指定的本地镜像
bash bin/studio check
bash bin/studio start
```

这是新部署的配置示例，不要覆盖正在使用的 `.env`。可配置 `LLM_BASE_URL`、`LLM_MODEL` 接入已有兼容 LLM；云端凭据放入 `secrets/qwen_api_key`。容器用户需有权写入 `state/studio/`。

远程浏览器访问需配置 HTTPS、来源和可达的 ICE/TURN。参考 `.env.example`、`deploy/Caddyfile` 和 `deploy/turnserver.conf.example`；启用相应 Compose profile。Renderer 是可选服务，需准备运行时、权重及人像素材，设置 `RENDER_URL`；GPU 配置由 `compose.gpu.yaml` 提供。

### 独立本地 Qwen 部署

本机已使用 [compose.local-llm.yaml](compose.local-llm.yaml) 将正式部署接到独立 Qwen 服务，与 Demo 容器分开：

| 项目 | 本机部署值 |
| --- | --- |
| Studio | `http://localhost:29401/`，避开 Demo 的 29400 |
| Qwen HTTP 映射 | 仅宿主机回环地址 `127.0.0.1:18000 → 容器 8000` |
| Studio 的 LLM 地址 | `http://127.0.0.1:18000/v1`，由覆盖文件注入 |
| 模型 | `qwen2.5-0.5b-instruct`，使用 `models/qwen/`，无需云端密钥 |
| 数据 | Studio 写入宿主机 `state/studio/`；模型只读挂载 |

本地 Qwen 接口使用 CPU 推理，一次仅接受一个生成请求，忙时返回 503；当前将请求输出上限限制为最多 32 token，并在系统提示后追加简短单句要求。正式适配器发送的 `max_tokens=120` 不会绕过该服务限制；因此本机结果不能直接代表云端 `qwen-plus`、长回复或高并发性能。

复用本次本地 LLM 部署时，保持完整文件组合：

```bash
docker compose -f compose.yaml -f compose.local-llm.yaml up -d --no-build --pull never
docker compose -f compose.yaml -f compose.local-llm.yaml ps
```

`bin/studio` 只加载基础配置，不会自动带上本地 LLM 覆盖文件；本机云端密钥未配置，后续启动应使用上述组合。需要重建时，使用同一组合显式执行 `build --pull=false studio melotts qwen` 后再启动。

构建、启动、查看和停止都应使用完整组合；停止时保留容器和数据：

```bash
docker compose -f compose.yaml -f compose.local-llm.yaml build --pull=false studio melotts qwen
docker compose -f compose.yaml -f compose.local-llm.yaml logs --tail 100 studio funasr melotts qwen
docker compose -f compose.yaml -f compose.local-llm.yaml stop
```

### 正式部署的分句流水配置

正式 `compose.yaml` 已透传以下环境变量，无需创建 `compose.lowlatency.yaml`：

| 变量 | 正式默认值 | 含义 |
| --- | --- | --- |
| `STUDIO_TTS_SENTENCE_STREAMING` | `1` | 按 LLM 增量分句并逐句合成；在 `.env` 设置 `0` 可恢复整段合成 |
| `STUDIO_TTS_CACHE_SIZE` | `0` | 合成结果缓存条数，默认关闭，支持 0–32 |
| `RENDER_URL` | 空字符串 | 默认循环视频；配置外部渲染后，即使分句开关为 1 也使用整轮处理 |
| `STUDIO_OPUS_FEC` | `1` | 默认启用 Opus FEC，发送仍需对端支持 |
| `STUDIO_RTC_DIAGNOSTICS` | `0` | 默认不抓取明文媒体和信令日志 |

上述值是 Compose 未被覆盖时的缺省值，不代表所有启动方式的全局默认。`Settings.load()` 在没有收到分句/FEC 环境变量时仍为关闭；正式 Compose 会显式注入 1。已有 `.env` 的 0/1 优先于 Compose 的缺省值，修改后需重建容器应用，单纯 restart 不会更新环境变量。

弱网模拟是网页连接参数，仍默认关闭，不随分句流水或 Opus FEC 一起开启。演示配置保留原有行为：默认 MeloTTS 入口启用分句流水，MOSS/Kokoro 入口关闭，三个入口的 TTS 缓存仍为 16；正式部署默认值不直接替换这些演示选项。

如需自定义，在现有 `.env` 中按需填写，不要用模板覆盖已有配置。以下不含 Opus FEC 覆盖项，保留正式缺省开启：

```dotenv
# 1 为分句流水，0 为整段合成
STUDIO_TTS_SENTENCE_STREAMING=1
# 缓存默认关闭，可按需要设为 1–32
STUDIO_TTS_CACHE_SIZE=0
# 保持为空才走分句流水和默认视频路径
RENDER_URL=
# 抓包诊断继续关闭
STUDIO_RTC_DIAGNOSTICS=0
```

确认基础配置的模型、镜像和密钥已准备好，在维护窗口执行：

```bash
# 只查看本节相关的最终配置值
docker compose -f compose.yaml config --format json | python3 -c 'import json,sys; e=json.load(sys.stdin)["services"]["studio"]["environment"]; print({k:e.get(k) for k in ("STUDIO_TTS_SENTENCE_STREAMING","STUDIO_TTS_CACHE_SIZE","RENDER_URL","STUDIO_OPUS_FEC","STUDIO_RTC_DIAGNOSTICS")})'
# 启动前检查，并使用已有镜像应用配置；必要时重建容器，会中不要执行
bash bin/studio check
bash bin/studio start
```

已有镜像必须包含分句实现；源码未打入镜像时需先显式构建或导入更新后的镜像，启动入口不会自动构建或拉取。若之前使用过 `compose.lowlatency.yaml`，其中的显式值仍会覆盖基础配置；可以在确认没有其他必要设置后改用基础部署入口。需要 GPU 或其他覆盖文件时，相关操作保持同一文件组合。

## 本机 Demo

在 WSL 的项目根目录执行，需要 Docker、Python 3，以及支持 `!reset` / `!override` 的 Docker Compose。Demo 入口合并 `compose.yaml` 和 `compose.demo.yaml`，同时启用 MOSS、Kokoro profiles。

```bash
bash bin/tts-groups check
bash bin/tts-groups start
bash bin/tts-groups status
```

`check` 检查必需模型文件存在且非空，以及镜像是否已在本机；`start` 使用 `--no-build --pull never` 启动并等待健康检查，不下载模型或构建镜像。

| 浏览器入口 | TTS | 音色 |
| --- | --- | --- |
| [默认入口](http://127.0.0.1:29400/) | MeloTTS | ZH |
| [MOSS 入口](http://127.0.0.1:29411/) | MOSS-TTS-Nano ONNX | Junhao |
| [Kokoro 入口](http://127.0.0.1:29412/) | Kokoro | zf_001 |

三个入口共用 FunASR、本地 Qwen 和 TURN，会话数据各自独立。无需云端 LLM 密钥。Chrome 打开页面后连接麦克风并允许访问，说话后停顿提交一轮；回复播放结束后可继续对话，结束时点击断开。

Demo 通过 Compose 网络访问模型服务，网页端口和 TURN TCP 端口发布到本机回环地址。默认网页端口可通过 `STUDIO_PORT` 调整，TURN 端口通过 `DEMO_TURN_PORT` 调整。

上表是缺省入口，不保证等于当前 `.env` 的值。正式部署与 Demo 共用项目根目录的 `.env`；本机正式部署已设置 `STUDIO_PORT=29401`、`STUDIO_OPUS_FEC=1`，这些显式值也会影响之后的 Demo 启动。保留已有 Demo 的 29400 入口时，可执行 `STUDIO_PORT=29400 bash bin/tts-groups start`；FEC 如需保持演示缺省关闭，再显式传入 `STUDIO_OPUS_FEC=0`。同机并行部署应为两组服务使用不同入口端口，避免无意重建或抢占另一组。

```bash
bash bin/tts-groups logs studio funasr melotts qwen demo-turn
bash bin/tts-groups logs studio-moss mosstts
bash bin/tts-groups stop
```

`stop` 保留容器、镜像、模型与数据卷。HTTP 健康检查可用 `curl -fsS http://127.0.0.1:29400/healthz`；完整功能需通过网页对话或集成测试确认。

### 模型与镜像准备

| 服务 | 模型目录 |
| --- | --- |
| FunASR | `models/funasr/{asr,online,vad,punc}/` |
| Qwen | `models/qwen/` |
| MeloTTS | `models/vits-melo-tts-zh_en/` |
| MOSS | `models/mosstts/{MOSS-TTS-Nano-100M-ONNX,MOSS-Audio-Tokenizer-Nano-ONNX}/` |
| Kokoro | `models/kokoro/` |

已有模型直接复用。缺项以 `check` 输出为准；模型准备辅助脚本为 `deploy/download_models.py`，执行前检查其中的代理设置，模型来源与哈希写入 `.local/setup/model-manifest.json`。

构建和启动分开执行：

```bash
# 仅补齐缺少的自建镜像
bash bin/tts-groups build
# 修改 Studio 源码或网页后重建，并启动以应用新镜像
bash bin/tts-groups build studio
bash bin/tts-groups start
```

构建目标支持 `base`、`studio`、`melotts`、`mosstts`、`kokoro`、`qwen`，`build all` 显式重建全部目标。Studio 依赖变化时先 `build base`，再构建依赖它的 Studio、MeloTTS、MOSS 镜像。构建复用缓存，不自动拉取基础镜像；缺少基础镜像时先导入或显式拉取。MeloTTS、MOSS 需要各自的离线 wheels；其他依赖安装在无缓存时可能需要网络。镜像标签与构建路径以 Compose 和 Dockerfile 为准。

Demo 默认使用从上游 `v1.4.29` 固定源码构建的 C++ 2pass 镜像 `xavatar-studio/funasr:1.4.29-2pass`。首次部署需要导入或构建该镜像，运行时挂载项目已有的 Paraformer、VAD 和标点模型。

```bash
docker compose -f compose.yaml -f compose.funasr-source.yaml build funasr
```

可用 `FUNASR_IMAGE` 覆盖 Demo 的 FunASR 镜像。

Demo 自动模式在麦克风音轨接入时建立一条 FunASR WebSocket，持续发送 16 kHz PCM。`slice_type=2` 提交本轮，回复期间听到的分段不排队，麦克风音轨或会话关闭时才发送结束指令。手动会话仍按轮连接 FunASR。

## 媒体链路与接口

浏览器只与 Studio 建立连接，模型服务由 Studio 调用。当前网页上传麦克风音频，视频轨为只接收，不上传摄像头画面。

### 媒体链路图

实线为默认处理链路，虚线为配置 `RENDER_URL` 后才启用的整轮口型渲染。浏览器与模型服务之间的调用均由 Studio 中转，默认视频与外部渲染二选一。

```mermaid
flowchart TD
    B[浏览器麦克风] -->|WebRTC：SRTP 加密音频| S[Studio / aiortc]
    S -->|WebSocket：16 kHz PCM 音频| A[FunASR]
    A -->|JSON：在线预览、离线终稿| S
    S -->|HTTP POST：聊天请求| L[LLM]
    L -->|SSE：增量文本| S
    S -->|HTTP POST：分句文本表单| T[TTS]
    T -->|HTTP：该段完整 PCM 音频| S
    S -.->|可选 HTTP：整轮 WAV| R[口型渲染服务]
    R -.->|完整 MP4| S
    V[默认内置循环视频] -->|本地解码与会话内复用| S
    S -->|WebRTC：SRTP 加密音频和视频| P[浏览器 audio / video 播放]
```

Studio 内部的媒体对接顺序如下；方法调用、异步队列和共享缓冲均在进程内，不是额外网络接口：

```text
上行：SRTP 解密 → RTP 修复与乱序处理 → Opus/PCMA 解码
     → track.recv() 音频帧 → Session 重采样
     → 16 kHz 单声道 s16le PCM → 自动分轮 → asyncio.Queue → FunASR

处理：ASR 离线终稿 → LLM SSE → 按句切分 → 有界句子队列 → 逐句 TTS
     → PCM 追加到 Playback；后续生成/合成可与已有音频播放重叠

下行：Playback 的 PCM/视频帧 → StudioTrack.recv()
     → aiortc 编码与 RTP 打包 → RED/FEC 等协商扩展 → SRTP 加密
     → 直连或 TURN 中继 → 浏览器解码、缓冲和播放
```

纠错扩展位于 `services/studio/rtc/`，通过包装当前连接的 aiortc 实例实现，没有直接修改已安装的 aiortc 源码；代码依赖固定的 aiortc 1.15.0 私有接口。HTTP 的 Caddy 入口负责页面、API 和信令，媒体走独立 WebRTC 通道；需要中继时使用 TURN。

### 模块之间的接口

| 对接方向 | 接口 | 数据 |
| --- | --- | --- |
| 浏览器 → Studio 信令 | `GET /api/ice`、`POST /api/rtc` | ICE 配置、SDP Offer/Answer、会话 ID 和连接级纠错/模拟参数 |
| 浏览器 ↔ Studio 媒体 | WebRTC，SRTP/SRTCP；可经 TURN 中继 | 上行音频，下行音频与视频；HTTP 信令接口不承载媒体数据 |
| aiortc → Session | 进程内 `track.recv()`、重采样和 `asyncio.Queue` | 解码音频帧转为 16 kHz、单声道、16 位小端 PCM |
| Studio → FunASR | `ASR_URL` 的 WebSocket 2pass 协议 | 开始/结束 JSON、二进制 PCM；返回在线预览和离线终稿 JSON |
| Studio → LLM | `POST {LLM_BASE_URL}/chat/completions` | JSON 聊天请求，`stream=true`；SSE 中读取 `choices[0].delta.content` |
| Studio → TTS | `POST {TTS_URL}/inference_sft` | 表单 `tts_text`、`spk_id`；返回 22050 Hz、单声道、16 位小端裸 PCM，无 WAV 头 |
| Studio → 可选 Renderer | `POST {RENDER_URL}/render` | 提交 `audio/wav`，返回完整 MP4 |
| Session → aiortc → 浏览器 | `Playback` 共享缓冲、`StudioTrack.recv()`、WebRTC | 音频每 20 ms 一帧，视频每 40 ms 一帧；浏览器通过 `track` 事件绑定播放器 |

信令和状态接口还包括：

| 接口 | 用途 |
| --- | --- |
| `GET /api/sessions/{id}/trace` | 查询本轮状态、文本预览和阶段诊断，页面每 400 ms 轮询 |
| `POST /api/sessions/{id}/start`、`stop` | 手动开始/结束录音；当前网页通过 `auto=true` 使用自动分轮 |
| `DELETE /api/sessions/{id}` | 断开并回收会话；页面退出时也尝试发送清理请求 |

FunASR 先接收 `mode=2pass`、`audio_fs=16000`、`wav_format=pcm` 等 JSON 参数，再接收二进制 PCM；录音结束发送 `is_speaking=false`、`is_end=true`。返回结果按 `mode`、`text`、`is_final` 等字段区分在线预览和离线终稿，最终文本才进入 LLM。TTS 表单的 `spk_id` 必须是目标引擎允许的音色标识。

默认视频只循环播放已有素材，不随回答生成口型。配置 Renderer 后，Studio 把整轮 PCM 包装为 WAV，等待返回 MP4 并解码成视频帧，之后再统一安排音视频播放。

主要实现位于 [前端](services/studio/web/client.js)、[信令入口](services/studio/__main__.py)、[会话编排](services/studio/session.py)、[模型适配](services/studio/providers.py)、[媒体轨](services/studio/media.py) 和 [共享 TTS 接口](services/common/tts/tts_common.py)。

## 弱网能力

连接前可选择 Opus/PCMA、VP8/H264。弱网模拟默认关闭，支持上行音频、下行视频或两者的随机/连续丢包；恢复不会抹除网络丢包统计。

| 能力 | 当前行为 |
| --- | --- |
| Opus FEC | 正式部署默认开启，演示部署默认关闭；可用 `STUDIO_OPUS_FEC=1/0` 显式开启或关闭服务端编码 FEC 和上行接收恢复，要求对端能力及有效 LBRR；否则回退 PLC |
| Opus 预期丢包 | `STUDIO_OPUS_PACKET_LOSS` 默认 10，范围 1–100，是编码参数，不是模拟丢包率 |
| PCMA PLC | 默认开启，可用 `STUDIO_PCMA_PLC=0` 关闭；属于丢包隐藏，无带内 FEC |
| VP8 / H264 | NACK、RTX、PLI、REMB，并按 Offer 协商 FIR |
| RED | 按 Offer 协商并发送冗余；当前 Chrome 的音频 RED 对应 Opus，不给 PCMA 虚构能力 |
| ULPFEC / FlexFEC | 自动优先选择 Offer 中的 `flexfec-03`，否则 RED+ULPFEC；可手选或关闭 |
| TWCC | 按 Offer 协商 transport-wide 序号及双向反馈，实际调整视频编码器码率 |

### 实现位置

这些是 Studio 的公共运行代码，正式部署与 Demo 共用；Demo 负责提供演示配置和页面入口，并非另有一套弱网实现。

| 文件（均位于 `services/studio/`） | 职责 |
| --- | --- |
| `rtc/uplink_loss.py` | 随机/突发丢包模拟：上行音频修复前丢弃、下行视频发送时丢弃 |
| `rtc/codec_policy.py` | 按对端能力配置本连接 Opus 发送 FEC |
| `rtc/opus_receive.py`、`rtc/pcma_receive.py` | 接收乱序、Opus FEC/PLC、PCMA 波形 PLC |
| `rtc/extended_media.py`、`rtc/rtp_repair.py`、`rtc/repair_packetizer.py` | RED/FEC 协商、封装、恢复、RTX 适配和纠错包长预留 |
| `rtc/twcc.py`、`rtc/video_resilience.py` | 传输反馈、实际视频编码器码率调整与关键帧反馈处理 |
| `rtc/rtc_diagnostics.py` | 按开关生成 RTC 抓包和信令诊断 |
| `config.py`、`__main__.py`、`web/client.js` | 加载配置、建立连接时安装策略、提交网页选择 |

### 默认开关与协商边界

RED、视频 FEC 与 TWCC 的连接缺省选项是 `audio_red=true`、`video_fec=auto`、`twcc=true`；页面“RTP 纠错”默认自动。它们表示允许协商，不保证每次连接全部启用：音频 RED 须匹配主编码，视频优先 FlexFEC，其次需同时支持 RED/ULPFEC，TWCC 需对端提供对应扩展与反馈能力。自定义客户端未提交 `rtp_repair` 时使用这些后端缺省值。

正式部署 PCMA PLC 默认开启；Opus FEC 默认开启但发送还需对端声明支持。演示 Compose 的 FEC 缺省为 0，已有 `.env` 显式值可覆盖；预期丢包率 10 是编码策略，不会主动丢包。弱网模拟默认 off，页面选择只在下次连接时生效；抓包诊断另由 `STUDIO_RTC_DIAGNOSTICS` 控制，默认 0。

TURN 在正式基础配置中未配置，不会因开启 FEC 自动启动；需设置浏览器可达的 `TURN_URL`，准备 `secrets/turn_secret`，并与 coturn 共享密钥一致。使用项目内 coturn 时另启用 `turn` profile；默认不强制浏览器只走 relay。TURN 解决连接可达性，FEC/PLC 处理丢包恢复或隐藏，两者用途不同。

FlexFEC 实现为 `flexfec-03` 单保护 SSRC，ULPFEC 为单层完整包保护。视频冗余通常增加约 25–50% 负载，短尾块可能更高；不能恢复所有丢包。TWCC 使用轻量 AIMD，并非完整 GCC/pacer。关闭网页 RTP 纠错扩展不会同时关闭 Opus FEC、PCMA PLC 或原有 RTX 等能力。

这些明细事件需开启 RTC 诊断后分析；诊断默认关闭时仍可使用轮次阶段耗时，不会自动生成这些信令事件文件。判断是否实际恢复应查看 `red.recovered`、`repair.summary` 和 `audio.decoder.summary` 的实际计数；判断码率调整查看 `twcc.feedback.received` 与 `video.encoder.bitrate`。日志事件名或 SDP 声明本身不能证明恢复成功。实现适配固定的 aiortc 内部接口，升级依赖需重新验证。

## 流式边界与延迟优化

### 哪些环节流式，哪些等待完整结果

以下按当前源码和正式基础配置说明；`.env` 或覆盖文件可以改变运行值。独立本地 LLM 部署同样使用这些分句规则，模型与响应长度限制另见部署说明。

| 环节 | 当前流式程度 | 向下一环节推进的条件 |
| --- | --- | --- |
| 麦克风 → Studio | 持续传输与解码 | 不等整段录音，逐帧输入；自动检测到语音后创建本轮 |
| Studio → FunASR | 边录边发、边收预览 | PCM 通常累计至少 1920 字节再发送，约为 60 ms 音频；录音结束时发送剩余数据和结束消息 |
| ASR → LLM | 等待本轮最终识别 | 在线文字仅用于预览，停止录音并取得离线终稿后才调用 LLM |
| LLM → Studio | SSE 增量接收 | 正式默认在 `RENDER_URL` 为空时按片段交给 TTS；关闭分句流水或配置外部渲染时，`reply()` 收齐完整回复后再合成 |
| 分句 LLM → TTS | 正式默认开启 | 启用 `STUDIO_TTS_SENTENCE_STREAMING=1` 且 `RENDER_URL` 为空时，按句末标点切分；未遇到句末且累计达到 48 字符时尝试按分句边界切分，结束时提交尾段 |
| 单次 TTS 请求 | 等待该次文本合成完整音频 | MeloTTS、MOSS、Kokoro 都先完成 `synthesize()`，再由共享接口返回 `web.Response(body=pcm)`；不是边推理边通过 HTTP 返回样本 |
| TTS → 播放缓冲 | 接收端支持分块，但受上游约束 | 普通模式按 HTTP 数据块追加缓冲；分句模式等单句 PCM 完整返回后追加，后续句可与已有音频播放重叠 |
| MOSS 内部解码 | 可按帧流式解码 | `MOSS_STREAMING=1` 只影响引擎内部；当前服务仍等临时 WAV 生成完并转换成完整 PCM 才返回 |
| 默认视频 | 本地文件解码与复用 | 每个会话首次使用时解码内置 `demo.mp4`，后续轮次复用；不调用口型渲染服务 |
| 外部口型渲染 | 整轮等待 | 等完整 LLM 回复、整轮 TTS 和完整 MP4，再解码并安排播放；配置此路径时分句流水不生效 |
| Studio → 浏览器播放 | 持续编码与传输 | 正常按音视频节拍发送；等待回复时发送占位帧，浏览器仍有网络、抖动缓冲和音频设备播放延迟 |

分句模式使用容量为 2 的队列连接 LLM 与 TTS，对每句串行合成；LLM 接收、TTS 和播放可以重叠，但不是无限制预生成，也不是逐 token 直接发声。自动模式在本轮处理或播放结束前不会开始处理下一句，当前没有打断回复的流程。

### 说完话后，时间主要花在哪里

正式默认且未启用 Renderer 时，可将首音频关键路径近似理解为：

```text
最后一个有声帧
→ FunASR 检测句尾并返回离线分段
→ ASR 结束后的最终识别等待
→ LLM 生成第一个可提交片段
→ 首片段 TTS 合成
→ 接收缓冲、播放调度和媒体编码
→ 网络、浏览器抖动缓冲及音频设备播放
```

正式默认分句流水无需等完整回答或后续句子的合成；显式设置 `STUDIO_TTS_SENTENCE_STREAMING=0` 后，中间两步恢复为“完整 LLM 回复 → 整段文本 TTS 合成”。配置外部 Renderer 时同样等待整轮结果，并额外等待视频生成。实际收益取决于 LLM 首段生成、TTS 耗时和负载，下文记录了本机三轮实测，但不构成通用性能基准或固定毫秒收益承诺。

Studio 检测到 60 ms 连续有声时开启自动轮次，由 FunASR 判断句尾，每轮录音上限 15 秒。普通播放路径在 PCM 达约 120 ms 音频量时安排播放；分句路径收到首句 PCM 即可安排，调度另加 40 ms。120 ms 是缓冲量门槛，并非必然额外等待 120 ms 墙钟时间；上游一次返回足量 PCM 时会立即跨过门槛。

### Studio 中转的开销与架构取舍

当前保留 Studio 统一中转和编排：ASR 的识别文本先返回 Studio 再提交 LLM，LLM 增量由 Studio 分句后调用 TTS，生成的 PCM 最终仍交给 Studio 的 WebRTC 发送端。Studio 同时管理会话、自动分轮、队列背压、超时与取消、播放缓冲、音视频同步和诊断。

中转会增加请求调度、序列化、数据复制和必要的重采样开销。本机这些服务同机部署，文本数据量较小，但目前没有单独测出中转耗时，也没有与直接串联做对照；不能把开销视为零，也不能据此断定它是主要瓶颈。已有三轮平均约 2.54 秒是端到服务端首帧的总耗时，不能用来估算中转占比。

| 对比项 | Studio 统一编排 | ASR → LLM → TTS 直接串联 |
| --- | --- | --- |
| 延迟与数据路径 | 有调用调度和数据复制，现有分句流水可让生成、合成与播放重叠 | 可能减少部分转发；收益取决于是否真正增量处理，不能仅凭少一跳确定 |
| 服务独立性 | 模型服务保持独立接口，便于替换后端和复用 | 上游需了解下游协议，或另增编排层，服务耦合与部署协调增多 |
| 会话与故障处理 | 会话 ID、顺序、背压、超时、取消及诊断集中维护 | 需跨服务传播状态、错误和取消信号，避免断开后仍继续生成或合成 |
| 媒体回传 | Studio 统一提供 WebRTC 音视频与播放缓冲 | 仍需 WebRTC 发送端，TTS 音频通常还要送到 Studio 或拆出的媒体服务 |
| 演进成本 | 可针对现有等待点逐项改进 | 需重新定义接口与生命周期，并验证诊断、并发和音视频同步行为 |

直接串联仍需等待 FunASR 判断句尾、ASR 收尾、LLM 首片段生成和 TTS 首片段合成。分句、TTS 排队、音频顺序和取消也需要相应模块处理。

**当前决定：保留 Studio 中转架构，优先优化真实等待点。** 后续按以下顺序推进，均不表示本次文档更新已实现这些改动：

1. 保持现有分句流水，先利用轮次事件区分 ASR 尾部、LLM 首片段、TTS 合成和服务排队，不因总延迟较高就直接重构。
2. 如果首片段 TTS 是主要等待，优先评估真正增量合成及 HTTP PCM 输出，让首批样本无需等完整片段合成；仅改成分块传输已生成的完整音频不能缩短模型合成本身的等待。
3. 再按实际场景评估句尾检测阈值、模型生成速度、冷启动、并发排队及播放缓冲，在响应速度、误截句和欠载之间验证取舍。
4. 只有确认 Studio 的 CPU、事件循环调度或音频复制成为瓶颈时，再评估拆分媒体处理、减少复制或调整服务数据路径。现有三轮小样本不足以支持改成直接串联的架构决策。

### 正式部署如何降低延迟

1. **先按诊断找等待点**：对比下面的首音频指标、ASR 尾部、LLM 首 token 和 TTS 首字节，分别观察首轮与后续轮次；分句流水中各阶段重叠，不能直接把阶段总耗时相加当成首音频延迟。
2. **保持默认分句流水**：在可接受循环视频时保持 `RENDER_URL` 为空，且不将 `STUDIO_TTS_SENTENCE_STREAMING` 设为 0，让首片段合成与后续文本生成重叠；正式 Compose 已透传此变量，无需额外覆盖文件。
3. **缩短首个文本片段和模型等待**：正式服务当前请求 `max_tokens=120` 并使用简短中文提示。按真实负载比较已部署模型的首 token、首片段及合成速度；优先减少不必要的长回复。提示词、token 上限和 48 字符切句策略目前在代码中，调整需要改代码并验证。
4. **检查服务排队与冷启动**：各 TTS 进程使用锁串行推理，并发请求可能排队；分别检查单句合成耗时、CPU 资源竞争及首次推理开销，再决定线程数、实例数或后端调整。内置视频每个会话首次解码也在首轮路径上。
5. **重复文本可按需缓存**：`STUDIO_TTS_CACHE_SIZE` 为 0 时不缓存，范围为 0–32；命中只能复用完全相同文本的 PCM，不适合用来改善所有新回复；正式 Compose 已透传，可在 `.env` 中按需设置，默认仍为 0。缓存位于进程内，更新模型或音色后应重建相应进程。
6. **网络与恢复分别评估**：核对实际 ICE 路径、RTT、丢包和浏览器缓冲；TURN 应能被部署环境访问，并按真实路径评估。保留所需 FEC/PLC，FEC 主要提高丢包时连续性，不能消除 ASR/LLM/TTS 的完整结果等待。
7. **进一步优化需要开发**：可考虑将句尾静音阈值配置化、实现真正增量 TTS HTTP 输出，或将渲染改成分段流水。降低静音门槛可能误截自然停顿，减小播放缓冲可能增加欠载，需用目标场景验证；这些能力当前尚未实现。

弱网模拟和明文抓包继续默认关闭。轮次阶段诊断不依赖开启抓包，日常定位首音频耗时可以直接下载轮次 JSON。

### 如何确认优化有效

轮次 JSON 的 `duration_ms` 提供：

| 指标或事件差值 | 含义 |
| --- | --- |
| `after_voice_to_audio` | 服务端最后有声帧到首个回复音频帧，是当前页面“说完到服务端首帧音频”的口径 |
| `after_input_to_audio` | 自动或手动结束录音到服务端首个回复音频帧，不包含此前句尾静音确认 |
| `after_input_to_asr` | 结束录音到 ASR 终稿完成，用于定位 ASR 尾部等待 |
| `llm.first_token - llm.start` | LLM 首个非空增量的等待时间，从 `events` 计算；不一定已经形成可提交给 TTS 的片段 |
| `tts.first_bytes - tts.start` | 首次合成请求到 Studio 收到音频字节的时间；缓存命中时走复用路径 |
| `media.audio_first_frame - tts.first_bytes` | PCM 到达后的播放安排与首帧输出等待，从 `events` 计算 |
| `media.end` 中的 `underrun_frames` | 播放时缓冲不足而补静音的次数，需和首音频指标一起比较 |

`media.audio_first_frame` 是服务端媒体轨交帧事件，不是浏览器扬声器实际出声时刻；它不包含后续编码发送、网络和浏览器播放延迟。网页 400 ms 的轮询只影响诊断显示刷新，不控制媒体发送。需要“实际听到”的延迟时，应另外采集浏览器播放或音频回环证据，当前没有自动化的用户耳端延迟指标。

## 数据与网页导出

正式部署的 `/data` 绑定到宿主机 `state/studio/`。Demo 的 `/data` 位于 Docker 命名卷：默认入口 `demo-data`、MOSS `studio-moss-data`、Kokoro `studio-kokoro-data`，由 Compose 项目名前缀区分。只有 Demo 无需创建本地 `state/`；正式部署需准备可由容器 UID/GID 写入的数据目录。两种部署均可通过网页导出，不必手动复制数据。

- 网页可下载已保存轮次 JSON，查看 ASR、LLM、TTS、渲染和媒体阶段的事件与耗时
- “链路诊断 → 会话抓包与日志”可下载当前或历史会话 ZIP；当前连接先断开并等待落盘，断开或刷新页面后仍可下载
- ZIP 包含已有的 PCAPNG、Offer/Answer SDP、信令日志、manifest 与轮次 JSON；未开启抓包时仅包含已有日志

### 明文 RTP/RTCP 抓包

默认关闭，仅排查需要时在 `.env` 设置 `STUDIO_RTC_DIAGNOSTICS=1`，并用实际部署的同一文件组合重新创建受影响的容器：基础正式部署用 `bash bin/studio start`，Demo 用 `bash bin/tts-groups start`，本机独立 Qwen 部署用上述双文件 Compose 命令。会中不要重建容器，排查结束后设回 0 并应用配置。会话诊断位于容器 `/data/<session-id>/rtc/`：

| 文件 | 内容 |
| --- | --- |
| `media.pcapng` | 双向明文 RTP/RTCP |
| `offer.sdp`、`answer.sdp` | 实际信令协商内容 |
| `signaling.jsonl` | 协商、状态、纠错、码率和错误事件 |
| `manifest.json` | 版本、ICE candidate pair、抓包丢记录、截断与写盘状态 |

Wireshark 中 `192.0.2.1` 代表 Studio，`192.0.2.2` 代表浏览器，均为合成地址。首组 RTP 端口为 5004/6004，RTCP 为 5005/6005，后续 transport 每组加 4；必要时使用 Decode As。动态 PT、MID、扩展 ID 以本次 SDP 为准。事件仅保存在 `signaling.jsonl`，可按 UTC、SSRC、序号及 RTP 时间戳与抓包关联分析。

发送记录在加密前，表示发送尝试；接收记录在认证解密后。模拟丢包前的包仍会出现在抓包中，应结合丢包注入日志分析。manifest 可确认队列丢记录或约 128 MiB 上限导致的截断。明文文件包含媒体和协商信息，分析后可删除。

## 验证与实测记录

详细命令见 [测试说明](tests/README.md)。

| 入口 | 用途 |
| --- | --- |
| `tests/unit/test_demo_cli.py` | Demo 命令、依赖检查及构建行为 |
| `tests/unit/test_rtp_repair.py` 等 | RTP/RTCP 线格式、恢复、编码码率及诊断回归 |
| `tests/integration/verify_production.py` | 正式部署固定录音回放，检查分句分支、实际 LBRR 和首帧延迟 |
| `tests/integration/smoke_demo.py`（`--service` 选择 melo、moss、kokoro） | 真实 ASR → LLM → TTS → WebRTC 完整会话 |
| `tests/browser/uplink_loss.cjs` | 真实 Chrome 的弱网及 codec 比较 |
| `tests/browser/comparison_server.py`、`verify_repair.py` | 隔离测试媒体源、抓包重放及恢复证据核对 |

单元测试使用保留的 `.venv`。浏览器测试使用独立 Chrome profile 与模拟麦克风输入；弱网比较应连接隔离测试服务，避免影响当前 Demo。测试抓包和结果是可重新生成的产物，原始报告不纳入版本控制；以下仅记录本次小样本结果及其口径。

### 本机正式部署验证记录（2026-12-05）

本次正式入口为 `http://localhost:29401/`，避开正在运行的 Demo 端口 29400。通过 `compose.yaml` 与 [compose.local-llm.yaml](compose.local-llm.yaml) 启动独立 FunASR、MeloTTS 和本地 Qwen 0.5B，LLM 为 `qwen2.5-0.5b-instruct`，没有使用默认云端 `qwen-plus`。

实际配置为分句流水开启、Opus FEC 开启、TTS 缓存关闭、`RENDER_URL` 为空；弱网模拟与抓包诊断均关闭。使用 [正式部署验证脚本](tests/integration/verify_production.py)，经真实 WebRTC 重放固定录音，三轮均在 LLM 完成前开始输出回复音频；实际下行检测到 319 个带 LBRR 冗余的 Opus 包。此次未注入丢包，因此验证了 FEC 已生成，不代表测试了丢包恢复率。

| 轮次 | 说完话到服务端首帧回复音频 |
| --- | --- |
| 1 | 2699.22 ms |
| 2 | 2518.04 ms |
| 3 | 2395.75 ms |
| 平均 | 2537.67 ms |

口径是 `after_voice_to_audio`，包含约 650 ms 的句尾静音确认，不包含后续网络与浏览器最终出声延迟。测试是固定录音驱动的 WebRTC 客户端，不是浏览器扬声器回环测量；三轮样本没有做改动前后的对照，也不能与云端模型延迟直接比较。原始报告保存在本机 `.local/verification/production-verification.json`，该目录不纳入版本控制。

## 目录

| 位置 | 用途 |
| --- | --- |
| `services/` | 各服务源码与 Dockerfile，见 [服务说明](services/README.md) |
| `services/studio/rtc/` | RTP/RTCP、纠错、拥塞反馈、模拟丢包与明文抓包 |
| `services/studio/web/`、`services/studio/assets/` | Studio 网页与内置媒体素材 |
| `services/common/tts/` | 三个 TTS 服务共享的 HTTP 和 PCM 处理代码 |
| `bin/` | Demo 与独立部署的操作入口 |
| `deploy/` | 部署检查、Demo 初始化、模型准备、HTTPS/TURN 配置 |
| `tests/` | `unit/` 协议及功能回归、`browser/` 真实 Chrome 验证、`integration/` 完整会话测试、`fixtures/` 输入素材 |
| `models/` | 本机模型，通过只读挂载提供给容器 |
| `delivery/` | [离线交付准备说明](delivery/README.md) |
| `.local/python/`、`.venv/` | 本机 Python 运行时和测试环境 |
| `.local/setup/` | 模型校验清单和现有容器引用的兼容配置 |
| `.local/weaknet/` | 后续弱网测试需要的 WAV/PCM 输入；测试结果按需重新生成 |

本机模型、环境和测试产物不属于交付源码。MeloTTS、MOSS 的 `wheels/` 是离线构建输入，运行已有镜像不需要重新安装它们。
