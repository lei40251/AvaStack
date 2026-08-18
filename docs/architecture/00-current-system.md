# 架构 00：当前实现与模型调用链

> **当前行为（Current behavior）：** AvaStack 当前仍是一个 Python 单体进程。ASR、LLM、TTS、数字人并不是四个相互直连的微服务；进程内部通过 Python 方法、回调和内存 Queue 协作，只有调用外部模型服务时才使用 HTTP、SSE 或 WebSocket。

本页先记录当前源码事实，避免把后续微服务目标误认为已经实现。

## 1. 当前系统边界

```mermaid
flowchart LR
    Browser["浏览器"]

    subgraph App["AvaStack Python进程"]
        Entry["app.py"]
        Routes["HTTP Routes"]
        RTC["RTCManager"]
        Sessions["SessionManager"]
        Avatar["AvatarSession"]
        TTS["TTS Client"]
        Feature["音频特征"]
        Model["数字人模型"]
        Output["Output"]
    end

    ASRService["ASR服务"]
    LLMService["LLM服务"]
    TTSService["TTS服务"]

    Browser -->|"HTTP / SDP"| Entry
    Browser <-->|"WebRTC RTP/RTCP"| RTC
    Entry --> Routes
    Entry --> RTC
    RTC --> Sessions --> Avatar
    Routes --> Avatar
    Routes -->|"chat"| LLMService
    RTC -->|"麦克风PCM"| ASRService
    Avatar --> TTS --> TTSService
    TTS -->|"16 kHz PCM"| Avatar
    Avatar --> Feature --> Model --> Avatar
    Avatar --> Output --> RTC
```

核心源码入口：

| 能力 | 当前所有者 |
|---|---|
| 应用装配 | {{source:../../../app.py::main}} |
| 配置合并 | {{source:../../../config.py::parse_args}} |
| 插件创建 | {{source:../../../registry.py::create}} |
| 业务HTTP接口 | {{source:../../../server/routes.py::setup_routes}} |
| WebRTC信令 | {{source:../../../server/rtc_manager.py::RTCManager}} |
| Session管理 | {{source:../../../server/session_manager.py::SessionManager}} |
| 上行音频 | {{source:../../../server/rtcrecv.py::RtcRecv}} |
| 下行Track | {{source:../../../server/webrtc.py::HumanPlayer}} |
| Avatar流水线 | {{source:../../../avatars/base_avatar.py::BaseAvatar}} |
| LLM调用 | {{source:../../../llm.py::llm_response}} |

## 2. 启动时做了什么

```mermaid
flowchart LR
    Script["启动脚本"]
    Env["CUDA / BLAS环境变量"]
    Config["conf.yaml + CLI"]
    Mode{"dev-no-model?"}
    Model["加载共享模型"]
    Assets["加载默认Avatar"]
    Warmup["GPU/CPU预热"]
    Managers["SessionManager / RTCManager"]
    Web["aiohttp路由与CORS"]
    Listen["监听端口"]

    Script --> Env --> Config --> Mode
    Mode -->|"否"| Model --> Assets --> Warmup --> Managers
    Mode -->|"是"| Managers
    Managers --> Web --> Listen
```

正式模式中，共享数字人模型、默认Avatar素材和一次推理预热发生在进程启动阶段。WebRTC业务Session则在收到 `/offer` 后按需创建。

不同Transport的启动行为：

| Transport | 当前行为 |
|---|---|
| `webrtc` | 等待浏览器 `/offer`，不预建业务Session |
| `rtcpush` | 监听成功后创建Session并主动推流 |
| `rtmp` | 创建固定Session `0` 并启动渲染 |
| `virtualcam` | 创建固定Session `0` 并启动渲染 |

## 3. 四类模型的实际关系

当前协调中心是 `AvatarSession`：

```text
ASR  --识别文字--┐
                  ├→ AvatarSession → TTS → PCM → 音频特征 → 数字人模型
LLM  --回复文字--┘
```

它们不是双向互调，而是有顺序的流水线。

### 3.1 文字直接播报

```text
POST /human type=echo
→ AvatarSession.put_msg_txt()
→ TTS文本Queue
→ TTS服务
→ 16 kHz PCM
→ AvatarSession.put_audio_frame()
→ 数字人音频特征
→ 数字人推理
→ 音视频输出
```

### 3.2 文字聊天

```text
POST /human type=chat
→ llm_response()
→ LLM流式回复
→ 按标点切成文本片段
→ AvatarSession.put_msg_txt()
→ TTS
→ 数字人
```

当前LLM固定通过OpenAI-compatible接口调用DashScope `qwen-plus`。每次请求没有持久化对话历史，也没有通过Registry选择Provider。

### 3.3 语音复述

当前WebRTC `flag=1` 路径：

```text
浏览器麦克风
→ RtcRecv
→ ASR
→ final识别文字
→ AvatarSession.put_msg_txt()
→ TTS
→ 数字人
```

这条路径不会自动经过LLM，因此它是“识别后复述”，不是完整语音对话。

### 3.4 原声直接驱动

`flag=0` 或上传音频时：

```text
用户PCM或音频文件
→ 16 kHz PCM
→ 音频特征
→ 数字人模型
```

这条路径绕过ASR、LLM和TTS。

## 4. 当前协议和进程内接口

| 上游 | 下游 | 当前方式 | 传递内容 |
|---|---|---|---|
| 浏览器 | `/offer` | HTTP POST | JSON包装的SDP Offer |
| `/offer` | 浏览器 | HTTP响应 | SDP Answer + `sessionid` |
| 浏览器 | `RtcRecv` | WebRTC RTP/SRTP | 浏览器音频Track |
| `RtcRecv` | ASR Client | Python方法 | NumPy `int16` PCM |
| FunASR Client | ASR服务 | WSS双向流 | 二进制PCM / JSON文本 |
| Routes | LLM Client | Python函数 + 线程池 | 用户文本、Avatar对象 |
| LLM Client | LLM服务 | HTTPS + SSE | JSON请求 / Token |
| ASR | Avatar | Python回调 | 识别文本 `str` |
| LLM | Avatar | Python回调 | 回复片段 `str` |
| Avatar | TTS | Python方法 + Queue | `(text, datainfo)` |
| CosyVoice Client | TTS服务 | HTTP POST Streaming | 表单 / 流式PCM |
| TTS | Avatar | Python回调 | 16 kHz mono `float32` PCM |
| Avatar | 音频特征 | Queue | 320 samples / 20 ms PCM |
| 音频特征 | 数字人模型 | Queue + Python调用 | Mel/Whisper/HuBERT特征 |
| 数字人模型 | Avatar合成 | Python返回值 | Tensor/NumPy嘴部图像 |
| aiortc | 浏览器 | RTP/RTCP + DTLS-SRTP | 编码音视频 |

## 5. 两种ASR不要混淆

顶层 `asr/` 是真正的语音识别：

```text
PCM → 文字
```

`avatars/audio_features/` 下的 `MelASR`、`WhisperASR`、`HubertASR` 实际是数字人音频特征提取：

```text
PCM → Mel / Whisper / HuBERT特征
```

> **建议修改（Recommended change）：** 后者应逐步改名为 `AudioFeatureExtractor`，避免与语音转文字ASR混淆。

数字人模型对应关系：

| 数字人模型 | 特征 | 结果处理 |
|---|---|---|
| Wav2Lip | Mel Spectrogram | 嘴部区域贴回原帧 |
| MuseTalk | Whisper Feature | UNet Latent、VAE解码、Mask融合 |
| UltraLight | HuBERT Feature | 面部区域缩放后贴回原帧 |

## 6. 当前WebRTC信令流

当前信令使用一次HTTP Offer/Answer，没有WebSocket信令，也没有Trickle ICE：

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant R as RTCManager
    participant S as SessionManager
    participant A as AvatarSession
    participant P as aiortc

    B->>B: createOffer并等待ICE收集完成
    B->>R: POST /offer
    R->>S: create_session(params)
    S->>A: 在线程池创建AvatarSession
    A-->>S: AvatarSession创建完成
    S-->>R: sessionid
    R->>P: 创建PeerConnection和Track
    R->>P: setRemoteDescription
    R->>P: createAnswer
    P-->>R: SDP Answer
    R-->>B: SDP Answer + sessionid
    B->>B: setRemoteDescription
    B<<-->>P: ICE / DTLS / SRTP
```

## 7. 当前媒体流

下行视频：

```text
BGR ndarray
→ PyAV VideoFrame(bgr24)
→ aiortc VideoTrack
→ H264/VP8
→ RTP/RTCP
→ DTLS-SRTP
→ 浏览器video
```

下行音频：

```text
16 kHz int16 PCM
→ PyAV AudioFrame(s16 mono)
→ aiortc AudioTrack
→ SDP协商的音频编码
→ RTP/RTCP
→ 浏览器audio
```

视频为25 FPS、40 ms一帧；音频为20 ms一块，所以一帧视频对应两个音频块。

进程内使用这些Queue解耦流水线：

```text
TTS msgqueue          待合成文本
AudioFeature.queue    20 ms PCM
feat_queue            模型音频特征Batch
res_frame_queue       推理图像、音频和帧索引
```

## 8. 当前实现的关键限制

- ASR识别结果没有自动进入LLM。
- LLM没有Session级对话历史。
- 打断不能可靠取消仍在生成的LLM。
- WebRTC主页默认只有下行Track，麦克风上行链路没有完整接通。
- `SessionManager.remove_session()` 只删除引用，没有统一释放Avatar、TTS、ASR和线程。
- H264最低码率被硬限制为2 Mbps，可能阻止弱网下继续降码率。
- 下行队列最大100帧，25 FPS下可能积压约4秒旧视频。
- TURN地址和测试凭证硬编码，不适合生产。

下一页：[架构 01：私有化目标架构](01-private-target.md)。
