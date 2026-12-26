# Studio 部署与使用

[本机 Demo](#本机-docker-demo) · [Windows 启停](#windows-一键启停) · [页面操作](#本机-demo-使用方法) · [制作头像](#docker-头像制作) · [Linux 正式部署](#正式部署) · [本地 Qwen](#独立本地-qwen-部署) · [离线交付](#离线交付准备)

## 本机 Docker Demo

### 首次准备统一 Demo

以下命令均在 Ubuntu WSL 的仓库根目录运行。需要 Docker Desktop 开启 WSL 集成，WSL 中存在 `/dev/dxg`、`/usr/lib/wsl`，并已准备[本地模型和镜像](#离线交付准备)。Studio 与渲染器复用本地基础镜像 `xavatar-studio/studio:0.1.1`，首次构建还需访问 Debian 软件源和 PyPI。启动前请确认所需端口未被占用。

```bash
test -f .env || cp .env.example .env
# 先核对 .env 中的模型、头像库和 DEMO_AVATAR_SOURCE 路径，再执行后续命令
bash bin/demo config -q
bash bin/demo prepare-avatar
bash bin/demo build studio wav2lip
bash bin/demo up -d --no-build --pull never --wait studio
```

- `bin/demo` 加载 [正式配置](../compose.yaml) 和 [Demo 配置](../compose.demo.yaml)。Compose 从根目录 `.env` 读取参数，改动后再次运行上面的 up 命令。
- `DEMO_PORT` 和 `DEMO_TURN_PORT` 控制本机端口，`DEMO_RENDER_PORT` 只用于容器内网。Studio 直接访问 `wav2lip` 服务。两种模式共用同一渲染器，保留模板中的三个流式与模式开关为 1。
- `DEMO_MODEL_DIR` 下需有 `DEMO_RENDER_MODEL` 指定的 XML、同名 BIN 和 `DEMO_RENDER_AVATAR` 指定的默认头像目录。`DEMO_AVATAR_DIR` 是可写头像库。上传照片和视频前请阅读[制作依赖和命令](#docker-头像制作)。
- 该部署面向本机 Intel GPU，不自动回退 CPU。开启 SIP 前请准备 [PJSUA2 绑定](sip.md#目录与依赖)。

### Windows 一键启停

在项目的 [bin/windows-docker](../bin/windows-docker) 目录双击以下脚本。三个入口均用于统一 Docker Demo。

| 入口 | 操作 |
|---|---|
| [start-docker-demo.cmd](../bin/windows-docker/start-docker-demo.cmd) | 按需启动 Docker Desktop，等 WSL 引擎就绪后启动整套服务并检查状态。通过后可打开 [Studio](http://127.0.0.1:29500/) |
| [stop-docker-demo.cmd](../bin/windows-docker/stop-docker-demo.cmd) | 日常停止。执行 `bash bin/demo down --remove-orphans`，检查本项目容器和网络已移除，保持 Docker Desktop 运行 |
| [stop-docker-all.cmd](../bin/windows-docker/stop-docker-all.cmd) | 项目停止并检查通过后，执行 `docker desktop stop --timeout 120`。**其他 Docker Desktop 项目也会停止运行** |

停止前请先结束通话。两个停止脚本都会清理同一 Compose 项目下的孤立容器，保留镜像、模型、命名卷和本地文件。容器可写层和本地容器日志会随容器移除，需要的日志请提前导出。若项目清理失败，脚本会保留 Docker Desktop 并显示错误。下次双击启动脚本即可重建容器。

### Windows 启动与状态检查

如需保留输出或调整等待时间，在项目根目录的 PowerShell 中执行以下命令。两个超时参数的单位均为秒，示例给出默认值。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\bin\windows-docker\docker-demo.ps1 -DockerTimeout 180 -ServiceTimeout 300
```

- 首次使用需要安装 Docker Desktop，开启 Ubuntu 的 WSL 集成，准备好 `.env`、镜像和模型。脚本沿用 `--no-build --pull never`，不会下载或构建镜像。
- 脚本从自身位置定位项目，支持映射盘和 WSL 共享路径。Docker 已就绪时直接复用。超时请先在 Ubuntu 执行 `docker info`，检查 WSL 集成。
- `demo-init` 退出码应为 0，其余 8 项应为 `running` 且 `healthy`。启动失败会显示异常服务和日志命令，双击时窗口保留。容器健康检查不含外部 SBC 注册，见 [SIP 日志](sip.md#实时查看注册和通话日志)。

### WSL 日常命令

[项目首页的命令表](../README.md#本机-demo)列出了启停、重建、状态和日志命令。

`up ... studio` 会同时启动 FunASR、Qwen、MeloTTS、MOSS、Kokoro、Wav2Lip 和 WebRTC TURN。只重启 Studio 会断开当前 WebRTC 和 SIP 通话，模型及渲染器继续运行。

**SIP 随 Studio 启停。** `.env` 未设置 `STUDIO_SIP_PORT` 或设为 `0` 时关闭 SIP。端口非零时，`STUDIO_SIP_REGISTER=1` 自动注册并续期，设为 `0` 使用静态 Trunk。参见 [PowerShell 命令](sip.md#powershell) · [SIP 模式与配置](sip.md#sip-模式与配置) · [注册和通话日志](sip.md#实时查看注册和通话日志)。

### 本机 Demo 使用方法

打开 [本机 Demo](http://127.0.0.1:29500/)，选择模式后点击「输入示例录音」或「连接麦克风」。切换模式前先断开。

| 模式 | 用法 |
| --- | --- |
| 对话 | 连接麦克风后说话，停顿后自动提交，回复播完继续听。播报期间可插话。识别与回复字幕显示在右栏。 |
| 原声直驱 | 戴耳机连接麦克风，看到「可以说话」后开口。Studio 回传原声与口型画面。 |
| 示例录音 | 点击「输入示例录音」使用当前模式的 MP3。直驱连续送入带停顿的录音，对话等上一轮处理结束再送下一句。 |

对话默认使用本地 FunASR、Qwen 和 MeloTTS。在「语音引擎」可选择已配置的 MOSS 或 Kokoro，重新连接后生效。弱网模拟默认关闭，编码与纠错选项随下次连接应用。

Demo 的「头像」区可从单人正面 JPG、PNG、MP4、MOV 或 WebM 制作头像。照片和视频均调用 xavatar 原有的 `avatars.wav2lip.genavatar_ext`，使用 S3FD 生成人脸裁图。镜像构建和权重准备见[Docker 头像制作](#docker-头像制作)。

文件需小于 32 MB，视频最长 10 秒。视频按 25 fps 处理，CPU 制作可能需要几分钟。生成的头像默认写入项目的 `services/studio/assets/avatars/`。可通过 `DEMO_AVATAR_DIR` 指定其他目录。头像库上限为 20 个。

下拉框在连接前选择。新头像制作成功后自动选中，可用于原声直驱和流式对话。当前会话要换头像时，先断开再连接。默认头像和新头像共用启动时加载的 INT8 模型。

### Docker 头像制作

构建前将 `.env` 的 `DEMO_AVATAR_SOURCE` 指向原 xavatar 仓库的 `avatars/wav2lip` 目录，默认是 `../xavatar/avatars/wav2lip`。构建会复制其中的 `genavatar_ext.py`、`face_detection/`，并从本机 Qwen 镜像复用 Python 3.12 CPU 版 PyTorch。运行时无需启动 Windows Python 或挂载 xavatar 源码。头像检测使用 CPU，口型渲染仍使用 Intel GPU。

首次准备或更新头像制作依赖时，在仓库根目录执行以下命令。已按上方首次准备完成构建的用户可以直接使用页面。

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

在页面断开当前通话，展开「从照片或视频制作头像」，填写名称并上传。生成成功后自动选中新头像，再选择直驱或对话。命令行方式见[头像接口](api.md#头像制作与选择)。端口改动后请同步替换示例中的 29500。

头像库需允许容器用户 UID 1000 读写，模型目录只读挂载。头像随宿主机目录持久化，重建容器不会清空。请勿将个人素材打包或提交到 Git。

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

### 弱网与诊断

网页「抓包与日志」下载会话 ZIP。活动会话下载前先断开；ZIP 包含已落盘的诊断文件。轮次列表和单轮 JSON 仍可通过 HTTP API 读取。正式部署的数据在 `state/studio/`，统一 Demo 使用 `xavatar-unified_demo-data` 命名卷。

开启 `STUDIO_RTC_DIAGNOSTICS=1` 后，可记录 PCAPNG、Offer/Answer SDP、信令日志及 manifest。明文文件可能含媒体和协商信息。[诊断字段](diagnostics.md) · [音频弱网说明](testing.md#音频弱网恢复)

## 正式部署

基础部署与 Demo 共用 FunASR 1.4.29 2pass 镜像，使用 [compose.yaml](../compose.yaml)，默认端口 29400，采用 Linux host 网络，并将宿主机 `state/studio/` 挂载为容器的 `/data`。

首次部署时，在 Linux 的仓库根目录创建 `.env`：

```bash
test -f .env || cp .env.example .env
```

依照 [.env.example](../.env.example) 填写配置，并按[离线交付准备](#离线交付准备)准备模型和镜像。云端 Qwen 密钥放在 `secrets/qwen_api_key`。已有兼容 LLM 可设置 `LLM_BASE_URL` 和 `LLM_MODEL`。准备好后执行：

```bash
bash bin/studio check
bash bin/studio start
```

首次需要构建 FunASR 时，可运行 `bash bin/studio build-funasr`。旧版 FunASR 镜像必须具备长连接分段协议，建议使用项目固定镜像。

启动后用 `bash bin/studio status` 查看容器状态，从部署主机访问 [Studio 健康检查](http://127.0.0.1:29400/healthz)。远程浏览器访问需准备 HTTPS、允许的 Origin 和可达的 ICE/TURN，配置示例见 [Caddyfile](../deploy/Caddyfile) 和 [TURN 配置](../deploy/turnserver.conf.example)。

### 独立本地 Qwen 部署

使用 [compose.yaml](../compose.yaml) 中的 `x-local-llm` 接入本地 CPU Qwen。Studio 沿用 `STUDIO_PORT`（默认 29400），Qwen 仅监听宿主机回环端口 18000。`bash bin/studio local-llm` 后可接 Compose 的 `up`、`build`、`stop` 等参数。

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

环境变量改动通过重新创建使用该配置的容器应用。源码改动需要相应的新镜像。

## 离线交付准备

统一 Docker Demo 另需 Wav2Lip INT8 模型、默认头像和 S3FD 权重。在联网构建机上准备好本地 Qwen CPU 镜像、Studio 基础镜像与 xavatar 源码，执行[头像制作准备与镜像构建](#docker-头像制作)。运行机器需导入镜像、准备配置并挂载模型和可写头像库，无需生成器源码。

```bash
# 联网构建机，在项目根目录执行
bash bin/demo prepare-avatar
bash bin/demo build studio wav2lip
bash bin/demo config --images | sort -u | xargs docker image save -o demo-images.tar

# 目标机另行复制模型目录与部署配置，准备本机 .env
docker image load -i demo-images.tar
bash bin/demo prepare-avatar /path/to/s3fd-619a316812.pth
bash bin/demo up -d --no-build --pull never --wait studio
```

S3FD 文件位于 `DEMO_MODEL_DIR/s3fd.pth`，校验值见 [s3fd.py](../services/studio/avatar/s3fd.py)。不要随镜像分发用户上传的头像。

仓库根目录下的 `delivery/` 用于存放另行准备的交付材料，当前仓库仅保留说明，不附带历史镜像归档、抓包或测试报告。

正式与 Demo 对话均使用 FunASR 1.4.29 2pass（`xavatar-studio/funasr:1.4.29-2pass`）。联网构建机可执行 `bash bin/studio build-funasr`，再随其他镜像导出。

交付需要按目标配置准备：

- 项目源码、Compose 配置和启动脚本，使用方式见 [项目 README](../README.md)
- Compose 实际引用的镜像；导出前通过 `docker compose ... config --images` 核对标签，以 `docker image save` 归档，目标机器以 `docker load` 导入
- `models/` 中目标服务需要的完整模型及来源、版本和哈希清单
- 源码重建所需的离线依赖，特别是 MeloTTS、MOSS 的 `wheels/`
- 目标环境自己的 HTTPS、TURN、LLM 配置与凭据
- 启用 Renderer 时所需的运行时、权重和人像素材

Demo 使用本地 Qwen，基础部署也可配置已有兼容 LLM。不要将当前 Demo 的数据卷、会话明文媒体、凭据或本机虚拟环境作为发布内容。

交付前记录源码版本、镜像摘要及模型校验值，在目标环境重新运行依赖检查和完整会话测试，见 [测试入口](testing.md)。
