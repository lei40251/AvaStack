# xavatar-studio

Studio 通过 WebRTC 接收浏览器音频，支持原声直驱和语音对话。对话使用 FunASR、兼容 OpenAI 的 LLM 和 TTS，可接入 Wav2Lip Renderer 回传动态待机与口型画面。

## 快速启动

- 在 Intel GPU + WSL2 上优先使用[统一 Docker Demo](#统一-docker-demo)，同一页面可切换原声直驱和语音对话。原有 Windows 本机 Demo 仍可单独使用。
- 部署 Linux 服务，按[正式部署](#正式部署)启动，默认入口端口为 `29400`。

### 统一 Docker Demo

在 Ubuntu WSL 仓库根目录运行。需要 Docker Desktop 开启 WSL 集成，WSL 中存在 `/dev/dxg`、`/usr/lib/wsl`，并已准备[本地模型和镜像](docs/deployment.md)。Studio 与渲染器复用本地基础镜像 `xavatar-studio/studio:0.1.1`，首次构建还需访问 Debian 软件源和 PyPI。不要同时运行占用相同端口的旧 Demo。

```bash
test -f .env || cp .env.example .env
bash bin/demo config -q
bash bin/demo prepare-avatar
bash bin/demo build studio wav2lip
bash bin/demo up -d --no-build --pull never --wait studio
bash bin/demo ps
```

日常从全部服务停止的状态启动，只需执行上面的 `bash bin/demo up -d --no-build --pull never --wait studio`。Studio 读取项目根目录的 `.env`。本机配置了非零 `STUDIO_SIP_PORT` 和 `STUDIO_SIP_REGISTER=1` 时，启动后自动注册 SIP，正常关闭时注销。示例配置默认关闭 SIP。详见 [PowerShell 整套启停、PJSUA2 依赖和注册日志](docs/sip-plan.md#启动重启和停止)。

打开 [本机 Demo](http://127.0.0.1:29500/)，选择模式后点击「输入示例录音」或「连接麦克风」。切换前先断开。对话默认使用本地 FunASR、Qwen 和 MeloTTS，也可以在页面选择 MOSS 或 Kokoro。

- `bin/demo` 加载 [正式配置](compose.yaml) 和 [Demo 配置](compose.demo.yaml)，并启用其中的 `x-unified` 配置。Compose 从根目录 `.env` 读取参数，改动后再次运行上面的 up 命令。
- `DEMO_PORT` 和 `DEMO_TURN_PORT` 控制本机端口，`DEMO_RENDER_PORT` 只用于容器内网。Studio 直接访问 `wav2lip` 服务，不使用 Windows 的渲染地址。两种模式共用同一渲染器，保留模板中的三个流式与模式开关为 1。
- `DEMO_MODEL_DIR` 下需有 `DEMO_RENDER_MODEL` 指定的 XML、同名 BIN 和 `DEMO_RENDER_AVATAR` 指定的默认头像目录。`DEMO_AVATAR_DIR` 是可写头像库，默认与 Windows Demo 共用。上传照片和视频前请阅读[制作依赖和命令](#docker-头像制作)。
- 查看日志用 `bash bin/demo logs -f studio wav2lip`。停止用 `bash bin/demo down`，保留命名卷。该部署面向本机 Intel GPU，不自动回退 CPU。

### Docker 头像制作

构建前将 `.env` 的 `DEMO_AVATAR_SOURCE` 指向原 xavatar 仓库的 `avatars/wav2lip` 目录，默认是 `../xavatar/avatars/wav2lip`。构建会复制其中的 `genavatar_ext.py`、`face_detection/`，并从本机 Qwen 镜像复用 Python 3.12 CPU 版 PyTorch。运行时无需启动 Windows Python 或挂载 xavatar 源码。头像检测使用 CPU，口型渲染仍使用 Intel GPU。

首次准备或升级旧 Demo 时，在仓库根目录执行以下命令。已按上方快速启动完成构建的用户可以直接使用页面。

```bash
# 自动下载并校验 S3FD，已有同名文件时只校验
bash bin/demo prepare-avatar
# 离线机器可改用以下命令导入本地权重
# bash bin/demo prepare-avatar /path/to/s3fd-619a316812.pth

# 修改生成脚本、检测依赖或更新旧镜像后重新构建
bash bin/demo build wav2lip
bash bin/demo up -d --no-build --pull never --wait studio
bash bin/demo logs --tail 50 wav2lip
curl -fsS http://127.0.0.1:29500/api/avatars
```

在页面断开当前通话，展开「从照片或视频制作头像」，填写名称并上传。生成成功后自动选中新头像，再选择直驱或对话。命令行方式见[头像接口](docs/external-api.md#头像制作与选择)。端口改动后请同步替换示例中的 29500。

头像库需允许容器用户 UID 1000 读写，模型目录只读挂载。头像随宿主机目录持久化，重建容器不会清空。请勿将个人素材打包或提交到 Git。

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

文件需小于 32 MB，视频最长 10 秒。视频按 25 fps 处理，CPU 制作可能需要几分钟。生成的头像默认写入项目的 `services/studio/assets/avatars/`。原生启动可通过 `--avatar-library` 指定其他目录。头像库上限为 20 个。

下拉框在连接前选择。新头像制作成功后自动选中，可用于原声直驱和流式对话。当前会话要换头像时，先断开再连接。默认头像和新头像共用启动时加载的 INT8 模型。

## 正式部署

基础部署与 Demo 共用 FunASR 1.4.29 2pass 镜像，使用 [compose.yaml](compose.yaml)，默认端口 29400，采用 Linux host 网络，并将宿主机 `state/studio/` 挂载为容器的 `/data`。

首次部署时，在 Linux 的仓库根目录创建 `.env`：

```bash
test -f .env || cp .env.example .env
```

依照 [.env.example](.env.example) 填写配置，并按[离线交付准备](docs/deployment.md)准备模型和镜像。云端 Qwen 密钥放在 `secrets/qwen_api_key`。已有兼容 LLM 可设置 `LLM_BASE_URL` 和 `LLM_MODEL`。准备好后执行：

```bash
bash bin/studio check
bash bin/studio start
```

首次需要构建 FunASR 时，可运行 `bash bin/studio build-funasr`。旧版 FunASR 镜像必须具备长连接分段协议，建议使用项目固定镜像。

启动后用 `bash bin/studio status` 查看容器状态，从部署主机访问 [Studio 健康检查](http://127.0.0.1:29400/healthz)。远程浏览器访问需准备 HTTPS、允许的 Origin 和可达的 ICE/TURN，配置示例见 [Caddyfile](deploy/Caddyfile) 和 [TURN 配置](deploy/turnserver.conf.example)。

### 独立本地 Qwen 部署

使用 [compose.yaml](compose.yaml) 中的 `x-local-llm` 接入本地 CPU Qwen。Studio 沿用 `STUDIO_PORT`（默认 29400），Qwen 仅监听宿主机回环端口 18000。`bash bin/studio local-llm` 后可接 Compose 的 `up`、`build`、`stop` 等参数。

```bash
bash bin/studio local-llm up -d --no-build --pull never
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
- **对话**：所有对话使用会话级 FunASR，在线结果用于字幕和插话，离线终稿提交一轮。配置实时 Renderer 时，待机送静音、播报送 TTS，打断后清理旧回复并回到动态待机。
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
| [SIP 接入](docs/sip-plan.md) | [本机 Docker 版 7115](docs/sip-plan.md#本机-docker-版-7115) 的目录、启停、注册和通话日志、中文乱码处理，以及静态 Trunk 联调 |
| [测试指南](docs/testing.md) | 单元测试、Demo 联调与弱网验证 |
| [离线交付](docs/deployment.md) | 镜像、模型、离线依赖与交付验收 |

接口默认值以代码与实际 Compose 组合为准。


### 可选低延迟渲染（Intel GPU + NVIDIA GPU）

在支持 Intel OpenVINO GPU 与 NVIDIA CUDA 的电脑上，可在原统一 Demo 的基础上切换渲染方式：

```bash
bash bin/demo-lowlatency up -d --no-build
```

同一台电脑恢复原渲染方式：

```bash
bash bin/demo up -d --no-build --remove-orphans
```

两种启动项共用原网页、语音识别、对话、TTS、头像库及端口。低延迟方式使用
`DEMO_MODEL_DIR` 下的 256×256 FP16 OpenVINO 模型 `wav2lip-256-fp16.xml/.bin`
和 CUDA 权重 `wav2lip256.pth`，并需要 `DEMO_AVATAR_SOURCE/models` 原模型代码。
可通过 `LOW_LATENCY_OV_MODEL`、`LOW_LATENCY_CHECKPOINT`、`LOW_LATENCY_NVIDIA_IMAGE`
更换对应配置。所需两个渲染镜像需预先准备。

在网页会话头像中选择静态头像可启用双 GPU 推理、插帧、20 FPS 输出及低延迟播放。
动态头像及整段渲染继续使用原 OpenVINO 渲染路径。两种启动方式分别适合不同电脑，
无需复制或调整 ASR、LLM 和 TTS 配置。
