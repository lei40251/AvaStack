# xavatar-studio

Studio 通过 WebRTC 接收浏览器音频，支持原声直驱和语音对话。对话使用 FunASR、兼容 OpenAI 的 LLM 和 TTS，可接入 Wav2Lip Renderer 回传动态待机与口型画面。

## 快速启动

- 体验原声直驱、数字人口型和语音对话，按下方命令启动 Windows Demo，入口为 `http://127.0.0.1:29500/`。
- 部署 Linux 服务，按[正式部署](#正式部署)启动，默认入口端口为 `29400`。

### Windows 本机 Demo

在 Windows PowerShell 进入仓库根目录后执行以下命令。WSL 仓库可以通过共享路径或映射盘符访问。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\bin\start-demo.ps1
```

命令中的执行策略仅作用于本次 PowerShell 进程，便于从 WSL 仓库运行脚本。

脚本会依次启动 WSL 中的 FunASR、本地 Qwen 和三种 TTS，再启动 Windows 上的 OpenVINO Renderer 和 Studio。就绪后启动命令会退出，Demo 在后台运行，可打开 [Studio Demo](http://127.0.0.1:29500/)。在同一条启动命令后加 `-Stop` 可停止 Studio 和 Renderer。WSL 模型容器可供下次复用，也可在 WSL 用 `bash bin/tts-groups stop` 单独停止。Windows 启动日志位于 `state/demo/launch-logs/`。

首次启动时，脚本会自动构建缺失的项目镜像（例如 Qwen），按需下载 Python 基础镜像和构建依赖。已有镜像会直接复用。离线启动可加 `-Offline`，提前准备所需镜像。

#### 首次准备

- 启动 Docker。使用 Docker Desktop 时，在设置中为仓库所在的 WSL 发行版启用 WSL 集成，并确认在该发行版可运行 `docker info`。准备 `models/` 下的模型和本地镜像，见[离线交付准备](docs/deployment.md)。在 WSL 可用 `bash bin/tts-groups --native-ports check` 检查资源，用 `bash bin/tts-groups status` 查看容器状态。
- 准备可用的 OpenVINO GPU 环境。脚本会复用已就绪的项目 Windows 虚拟环境，也可用 `-Python` 指定已装好依赖的 Python 3.12。首次准备需要 Windows 上的 `uv`，脚本会将 Python 3.12 放在 `.local/windows-demo-python/`，并在 `.local/windows-demo-venv/` 安装依赖。
- 默认从 `models/wav2lip-direct/` 读取 `wav2lip-real-int8.xml`、同名 `.bin` 和 `wav2lip256_avatar1/`。头像目录包含 `full_imgs`、`face_imgs`、`coords.pkl`，脸部裁图为 256×256。资源放在其他目录时，用 `-Model` 和 `-Avatar` 指定。

## 本机 Demo 使用方法

| 模式 | 用法 |
| --- | --- |
| 对话 | 连接麦克风后说话，停顿后自动提交，回复播完继续听。播报期间可插话。识别与回复字幕显示在右栏。 |
| 原声直驱 | 戴耳机连接麦克风，看到「可以说话」后开口。Studio 回传原声与口型画面。 |
| 示例录音 | 点击「输入示例录音」使用当前模式的 MP3。直驱连续送入带停顿的录音，对话等上一轮处理结束再送下一句。 |

对话默认使用 MeloTTS。在「语音引擎」可选择已配置的 MOSS 或 Kokoro，重新连接后生效。弱网模拟默认关闭，编码与纠错选项随下次连接应用。

Demo 的「头像」区可从单人正面 JPG、PNG、MP4、MOV 或 WebM 制作头像。照片和视频均调用 xavatar 原有的 `avatars.wav2lip.genavatar_ext`，使用 S3FD 生成人脸裁图。默认使用同级的 `xavatar` 仓库，可通过 `--xavatar-root` 指定其他路径。头像制作需要 PyTorch、OpenCV、Pillow、tqdm 和 S3FD 权重。可通过 `--xavatar-python` 指定独立的 xavatar Python 环境；Renderer 仍需 Pillow 来校正上传照片的方向。

文件需小于 32 MB，视频最长 10 秒。视频按 25 fps 处理，CPU 制作可能需要几分钟。生成的头像默认写入项目的 `services/studio/assets/avatars/`，提交时可将完整头像目录与代码一起纳入 Git。可通过 `--avatar-library` 指定其他目录。头像库最多保存 20 个新头像。

下拉框在连接前选择。新头像制作成功后自动选中，可用于原声直驱和流式对话。当前会话要换头像时，先断开再连接。默认头像和新头像共用启动时加载的 INT8 模型。

## 正式部署

基础部署使用 [compose.yaml](compose.yaml)，默认端口 29400，采用 Linux host 网络，并将宿主机 `state/studio/` 挂载为容器的 `/data`。

首次部署时，在 Linux 的仓库根目录创建 `.env`：

```bash
test -f .env || cp .env.example .env
```

依照 [.env.example](.env.example) 填写配置，并按[离线交付准备](docs/deployment.md)准备模型和镜像。云端 Qwen 密钥放在 `secrets/qwen_api_key`。已有兼容 LLM 可设置 `LLM_BASE_URL` 和 `LLM_MODEL`。准备好后执行：

```bash
bash bin/studio check
bash bin/studio start
```

启动后用 `bash bin/studio status` 查看容器状态，从部署主机访问 [Studio 健康检查](http://127.0.0.1:29400/healthz)。远程浏览器访问需准备 HTTPS、允许的 Origin 和可达的 ICE/TURN，配置示例见 [Caddyfile](deploy/Caddyfile) 和 [TURN 配置](deploy/turnserver.conf.example)。

### 独立本地 Qwen 部署

[compose.local-llm.yaml](compose.local-llm.yaml) 将本地 CPU Qwen 接到正式 Studio，入口为 29401。启动、构建和停止均使用同一文件组合：

```bash
docker compose -f compose.yaml -f compose.local-llm.yaml up -d --no-build --pull never
```

### 正式部署的分句流水配置

| 变量 | 基础 Compose 默认值 | 用途 |
| --- | --- | --- |
| `STUDIO_TTS_SENTENCE_STREAMING` | `1` | 兼容循环视频路径按句合成 |
| `STUDIO_MAX_SESSIONS` | `4` | 单进程会话上限，正整数。包含协商和清理中的连接 |
| `STUDIO_TTS_CACHE_SIZE` | `0` | TTS 结果缓存条数，上限 32 |
| `STUDIO_DIRECT_RENDER_URL` | 空 | 会话级 Renderer WebSocket |
| `STUDIO_RENDER_REPLY_STREAMING` | `1` | 配置上述 WebSocket 后，对话走会话级渲染和分句 TTS |
| `RENDER_URL` | 空 | 可选批量口型渲染 HTTP 地址，兼容路径按轮处理 |
| `STUDIO_OPUS_FEC` | `1` | Opus 带内 FEC，实际发送需对端协商 |
| `STUDIO_RTC_DIAGNOSTICS` | `0` | 明文媒体抓包开关 |

环境变量改动通过重新创建使用该配置的容器应用。源码改动需要相应的新镜像。离线准备见 [交付说明](docs/deployment.md)。

## 媒体链路与接口

- **原声直驱**：上行转为 16 kHz 单声道 PCM，每 40 ms 对应一张口型帧。暂时没有上行 PCM 时用静音维持动作。音频按自己的播放时隙发出，上行 Opus 在 FEC 关闭时也使用乱序缓冲。
- **对话**：启用会话级 FunASR 时，在线结果用于字幕和插话，离线终稿提交一轮。配置实时 Renderer 时，待机送静音、播报送 TTS，打断后清理旧回复并回到动态待机。
- **兼容播放**：未配置实时 Renderer 时，按配置使用批量渲染或内置循环视频。

直驱以 **560 ms** 作为新建播放缓冲的目标，对话首轮的渲染缓冲目标为 **320 ms**。这些是服务端调度参数，端到端回传还包含传输、编解码和浏览器播放。

## 弱网与诊断

网页「抓包与日志」下载会话 ZIP。活动会话下载前先断开；ZIP 包含已落盘的诊断文件。轮次列表和单轮 JSON 仍可通过 HTTP API 读取。正式部署的数据在 `state/studio/`，原生 Demo 使用 `STUDIO_DATA_DIR`。

开启 `STUDIO_RTC_DIAGNOSTICS=1` 后，可记录 PCAPNG、Offer/Answer SDP、信令日志及 manifest。明文文件可能含媒体和协商信息。[诊断字段](docs/trace-schema.md) · [音频弱网说明](docs/audio-resilience.md)

## 文档与测试

[服务架构](docs/architecture.md) · [Studio 模块入口](services/studio/README.md) · [Studio 源码学习指南](docs/studio.md)

| 文档 | 内容 |
| --- | --- |
| [外部对接](docs/external-api.md) | WebRTC 建连、直驱与对话、状态、日志下载、模型服务替换 |
| [模块接口](docs/module-interfaces.md) | Studio 内部编排、队列、媒体轨和生命周期 |
| [协议参考](docs/protocol-reference.md) | FunASR、LLM、TTS、Renderer 与 RTP/RTCP 消息 |
| [诊断字典](docs/trace-schema.md) | 直驱与对话 trace、阶段事件、诊断 ZIP 和 RTC 记录 |
| [音频弱网](docs/audio-resilience.md) | RED、Opus FEC、PLC 与抓包排查 |
| [术语表](docs/glossary.md) | 媒体与协商术语 |
| [联调记录](docs/media-integration.md) | 2026-12-06 测试范围与结果 |
| [SIP 接入](docs/sip-plan.md) | 电话接入、依赖安装与本机回环 |
| [测试指南](docs/testing.md) | 单元测试、Demo 联调与弱网验证 |
| [离线交付](docs/deployment.md) | 镜像、模型、离线依赖与交付验收 |

接口默认值以代码与实际 Compose 组合为准。
