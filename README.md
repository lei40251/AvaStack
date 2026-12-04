# xavatar-studio

独立的数字人部署工程。Studio 提供浏览器入口、WebRTC 和会话诊断，FunASR、TTS、口型渲染分别部署到容器。Qwen 通过 OpenAI 兼容接口接入。工程可放在任意目录，运行时无需原 xavatar 的源码、环境或缓存。

## 服务边界

| 服务 | 接口 | 交付内容 |
| --- | --- | --- |
| Studio | 浏览器 HTTPS、WebRTC | 镜像、部署配置和诊断目录 |
| FunASR | WebSocket 2pass | CPU 运行镜像、ASR、流式 ASR、VAD 和标点模型 |
| MeloTTS | HTTP `/inference_sft` | CPU 镜像和中文 ONNX 权重 |
| Renderer | HTTP `POST /render`，输入 WAV，输出 MP4 | 带合法授权的推理运行时、权重和人像 |
| Qwen | OpenAI 兼容流式接口 | 云端凭据，或客户本地 LLM 服务地址 |
| HTTPS、TURN | Caddy、coturn | 按客户网络选择的可选服务 |

Studio 使用 Linux 主机网络，WebRTC 可以看到主机的真实网卡。FunASR、MeloTTS 和 Renderer 的宿主机端口只映射到回环地址，Studio 默认使用这些本机端口。浏览器只访问 Studio 域名及协商出的媒体路径。跨网或 NAT 环境使用可达的 TURN。远程浏览器访问时启用 HTTPS，并使用客户端信任的证书。

## 默认演示视频

默认使用 Studio 镜像内的无声循环视频，MeloTTS 的音频照常播放。默认 Compose 不启动 Renderer，也不需要其模型和素材。视频用于占位演示，画面不会跟随口型。

启用真实渲染时，将 `renderer` 加入 `COMPOSE_PROFILES` 并设置 `RENDER_URL`。如使用独立外部 Renderer，只设置该服务的地址即可。

## Windows Chrome 本机 Demo

在 WSL 中进入项目根目录，确认 Docker 可访问，Compose 支持配置中的 `!reset` 和 `!override`。准备以下资源。

| 组件 | 本机镜像或文件 |
| --- | --- |
| Studio | `xavatar-studio/studio:0.1.1` 是基础镜像，来自 `delivery/studio-demo-image.tar`。启动命令使用当前源码构建 `xavatar-studio/studio:0.1.2-demo`。 |
| FunASR | `xavatar-studio/funasr:0.1.0-offline` 和 `models/funasr/{asr,online,vad,punc}/` 下的完整模型。 |
| MeloTTS | `models/vits-melo-tts-zh_en/` 中的模型，以及 `services/melotts/wheels/` 内的离线运行包。启动时构建 MeloTTS 镜像。 |
| Qwen | `xavatar-studio/cosyvoice:0.1.0` 提供本地 Qwen 的 Python 运行环境。`models/qwen/` 存放 Qwen2.5-0.5B-Instruct 的 safetensors、配置和分词器文件。 |
| TURN | 本机已准备好的 `coturn/coturn:4.6.3` 镜像。Demo 初始化服务会准备临时凭据。 |

已有镜像归档时先用 `docker load -i <归档路径>` 导入，归档内容见[交付备料说明](delivery/README.md)。默认入口使用本地 Qwen、MeloTTS 和内置视频，无需 DashScope 密钥。

```sh
docker compose -f compose.yaml -f compose.demo.yaml up -d --build --pull never --wait --wait-timeout 150 studio
```

1. 在 Windows Chrome 打开 `http://127.0.0.1:29400/`，点击 **连接麦克风**并允许访问，等页面显示 WebRTC 已连接。
2. 说一句完整的中文，例如“请用一句话介绍你自己”，停顿约 650 ms，页面会自动提交这一轮。确认识别和回复文字出现、语音可听见、回复期间有视频画面。
3. 回复播完后再说一句，确认同一连接能继续对话。在 **已保存的轮次** 中选择记录并点击 **下载所选轮次 JSON**。测试结束后点击 **断开**。

Docker 将网页端口 `29400/tcp` 和浏览器 TURN 端口 `3478/tcp` 发布到本机回环地址，模型服务通过 Compose 网络访问。端口冲突时可设置 `STUDIO_PORT` 或 `DEMO_TURN_PORT`。若改了 `STUDIO_PORT`，浏览器也要使用新端口。

### 查看状态与排查

```sh
docker compose -f compose.yaml -f compose.demo.yaml ps
docker compose -f compose.yaml -f compose.demo.yaml logs --tail 100 studio funasr melotts qwen demo-turn
curl -fsS http://127.0.0.1:29400/healthz
```

| 现象 | 检查位置 |
| --- | --- |
| 页面打不开 | 确认 `studio` 正常运行，并核对 `ps` 显示的宿主机端口。`/healthz` 只确认 Studio HTTP 服务可响应，完整验收需完成网页对话。 |
| 麦克风连接失败 | 检查 Chrome 的站点麦克风权限、所选输入设备和 `demo-turn` 状态。页面已打开但连接失败时，查看链路诊断里的 ICE 和 DTLS 状态。 |
| 某轮处理失败 | 下载轮次 JSON，按 `events` 中 `failure.at` 定位 `asr`、`llm`、`tts`、`render` 或 `media`，再查对应服务日志。 |

默认入口使用 `demo-data` 卷，两个对比入口分别使用自己的数据卷。每轮文件位于容器 `/data/<会话 ID>/<轮次 ID>.json`。停止默认 Demo 时，可用以下命令保留诊断卷并移除容器。

```sh
docker compose -f compose.yaml -f compose.demo.yaml down
```

Demo 默认使用 MeloTTS。MeloTTS 权重和运行包通过 Sherpa-ONNX 与 PyPI 获取，示例目录分别为 `models/vits-melo-tts-zh_en` 与 `services/melotts/wheels`。运行包版本和 SHA256 见 `services/melotts/requirements.txt`，模型来源及校验值见 `delivery/melotts-model.manifest.json`。

试验 MOSS-TTS-Nano ONNX（纯 CPU、内置音色 `Junhao`）时，准备 `models/mosstts/MOSS-TTS-Nano-100M-ONNX` 与 `models/mosstts/MOSS-Audio-Tokenizer-Nano-ONNX`，以及 `services/mosstts/wheels/` 内的离线运行包。以下命令同时构建共用的 Demo Studio 镜像并启动两个入口。

```sh
docker compose -f compose.yaml -f compose.demo.yaml -f compose.moss.yaml \
  -f compose.compare.yaml up -d --build --pull never --wait --wait-timeout 150 studio studio-moss
```

MOSS 入口为 `http://127.0.0.1:29411/`。该配置默认使用官方 `fixed` 采样模式与流式解码，推理不依赖 PyTorch；运行包版本和 SHA256 见 `services/mosstts/requirements.txt`，模型来源及校验值见 `delivery/moss-model.manifest.json`。此适配层仅支持内置音色，未开放参考音频克隆。

### TTS 对比与选型

实时对话默认使用 **MeloTTS**。长篇播报使用 **Kokoro**，按句段合成后拼成一段 PCM 连续播放。需要缩短开口等待且接受 `Junhao` 音色时，可选 **MOSS-TTS-Nano**。

对比时各入口共用 FunASR、Qwen 与 TURN，会话数据独立保存。

| TTS 引擎 | 端口 | 音色与采样率 | 已知表现与取舍 |
| --- | --- | --- | --- |
| MeloTTS | `29400` | `ZH`，22050 Hz | **默认。** CPU 上运行 Sherpa-ONNX，可离线部署。同句首包约 4.8 秒，单次音频上限 15 秒，适合短轮对话。 |
| Kokoro-82M-v1.1-zh | `29412` | `zf_001`，22050 Hz | **长篇播报。** 修复前的短句首包约 7.4 秒。修复后单条回复支持最长 60 秒音频，先合成完整 PCM 再播放，开口时刻取决于整段合成耗时。 |
| MOSS-TTS-Nano | `29411` | `Junhao`，22050 Hz | **低延迟备选。** 同句首包约 2.6 秒，是当次四个引擎里最快的。CPU 推理，整段合成后返回 PCM，单次上限 15 秒。合成记录（交付目录中的 `delivery/mosstts-smoke.json`） |
| CosyVoice 300M | `29410`（已停用） | `中文女`，22050 Hz | 独立 CPU 冒烟中合成 2.23 秒音频耗时 8.26 秒。合成记录（交付目录中的 `delivery/cosyvoice-smoke.json`） |
| Qwen3-TTS-0.6B | `29413`（已停用） | `Vivian`，22050 Hz | 已完成网页验证，暂无同口径首包或音质记录。评估时在 CPU 上整段生成，限制 200 字输入和 15 秒音频。 |
| CosyVoice3-0.5B | `29414`（已停用） | 固定参考音色，24000 Hz | 同句首包约 18.7 秒，实时对话等待较长。需要参考音频及额外的 ONNX Runtime。合成记录（交付目录中的 `delivery/cosyvoice3-smoke.json`） |

#### 验证过程

1. 从 Studio 容器发同一句中文短句，记录 MeloTTS、Kokoro、MOSS 和 CosyVoice3 的 HTTP 首包时间。每款只有一次样本，计时范围是 TTS 请求到收到首批 PCM，不含 ASR、LLM 和网页播放。CosyVoice 300M 的数字来自独立容器、不同文本的整段合成。
2. Kokoro 曾对一条 104 字的回复返回 HTTP 422，原因是合成音频超过原来的 15 秒上限。修复后，Kokoro 适配层和对应 Studio 实例都支持最长 60 秒音频，播放等待时间随音频时长调整。对比配置也恢复了 `29400` 到 MeloTTS 的路由，MOSS 使用独立入口 `29411`。
3. 更新后，先在网页验证 A 组的 Kokoro 长回复和 `29400` 默认入口，再切 B 组验证 Qwen3-TTS 和 CosyVoice 300M，最后恢复 A 组。本次选型以现有延迟记录、长回复支持和部署成本为依据。六款模型的音质、自然度和读音准确性暂无统一评分。

### 启动保留的三个入口

准备好前述默认入口和 MOSS 的依赖，并将 Kokoro 的 `config.json`、`kokoro-v1_1-zh.pth`、`voices/zf_001.pt` 放到 `models/kokoro/` 下对应位置。Kokoro 首次构建时需要能访问 Dockerfile 使用的系统与 Python 软件源。运行以下命令启动三个入口，脚本在容器通过健康检查后打印默认访问地址。

```sh
bash bin/tts-groups
```

对比入口的 `ps` 和 `logs` 使用下方同一组 Compose 文件。停止对比入口时执行 `down`，诊断卷会保留。

```sh
docker compose -f compose.yaml -f compose.demo.yaml -f compose.moss.yaml \
  -f compose.kokoro.yaml -f compose.compare.yaml -f compose.compare2.yaml down
```

## 客户安装

交付包由镜像归档、此部署目录、模型与人像素材组成。安装机准备 Linux、Docker Compose 和 Python 3。使用 GPU 推理时，另外准备相容的 GPU 驱动和容器运行环境。

从交付根目录执行以下操作。模型与素材的具体摆放见下一节。

```sh
cp .env.example .env
mkdir -p secrets state/studio
docker load -i images.tar
bash bin/studio check
bash bin/studio start
bash bin/studio status
```

- 本机浏览器默认访问 `http://127.0.0.1:29400`。客户远程访问时，在 `.env` 配置 `STUDIO_HOSTNAME`、`STUDIO_ORIGIN`、账号及密码哈希，加 `COMPOSE_PROFILES=https`。Caddy 在 80/443 提供入口。客户已有 TLS 入口时，可由现有反向代理转发到 Studio 的回环端口，并配置相同的 `STUDIO_ORIGIN`。
- 要启用 TURN，在 `COMPOSE_PROFILES` 中加入 `turn`，参考 `deploy/turnserver.conf.example` 生成 `secrets/turnserver.conf`。在 `secrets/turn_secret` 保存同一个共享密钥，在 `.env` 设置客户端可达的 `TURN_URL`。示例 TURN 端口是 3478，示例中继 UDP 范围为 49160–49260，根据实际网络映射并放行。
- Studio 默认容器 UID/GID 是 1000。客户安装时将 `LOCAL_UID`、`LOCAL_GID` 设为目录实际所属用户，并确保该用户可读 `secrets`、可写 `state/studio`。
- 渲染需要 NVIDIA GPU 时，在命令中加 `--gpu`，例如 `bash bin/studio --gpu start`，并通过 `.env` 中的 `RENDER_GPU` 选择设备。
- 日志用 `bash bin/studio logs studio` 查看，停止用 `bash bin/studio stop`。启动脚本只使用本机已导入的镜像。

## 模型、凭据和发布镜像

```text
models/funasr/{asr,online,vad,punc}/  各自的完整 ONNX 模型目录
models/vits-melo-tts-zh_en/            MeloTTS ONNX 权重、词典和规则文件
models/renderer/model.pth            获授权的渲染权重
assets/renderer/avatar.png           获授权的人像
secrets/qwen_api_key                 云端 Qwen 的密钥
state/studio/                        每轮诊断摘要
```

FunASR 的 online 目录应包含编码器和解码器。MeloTTS 使用 `TTS_SPEAKER=ZH` 和 `TTS_SAMPLE_RATE=22050`。使用本地 OpenAI 兼容 LLM 时配置 `LLM_BASE_URL` 和 `LLM_MODEL`。密钥文件由客户环境注入。

交付镜像在发布机生成。构建 Studio 和 MeloTTS 镜像使用本项目代码。Renderer 构建时，将 `RENDERER_BASE` 指向已准备好的合法授权运行时，镜像内提供 Python、推理依赖、FFmpeg 与配置所指的推理脚本。公开版 Wav2Lip 的源码与权重按其上游许可限制处理，商用交付以取得的授权为准。

```sh
docker compose build studio melotts renderer
docker compose pull funasr
# 交付中包含 HTTPS 和 TURN 时也准备相应镜像。
docker compose --profile https --profile turn pull https turn
mapfile -t images < <(docker compose --profile https --profile turn config --images | sort -u)
docker image save -o images.tar "${images[@]}"
```

发布时记录源码版本、镜像摘要、权重来源与校验值。全离线部署需同时准备本地 LLM，云端 Qwen 模式需要可用的出网路径。

## 源码导读

| 位置 | 职责 |
| --- | --- |
| `bin/studio`、`deploy/check.py` | 客户部署的启停、日志和启动前的模型、文件与镜像检查。 |
| `bin/tts-groups`、`compose.demo.yaml`、`compose.compare*.yaml` | 本机联调和 TTS 对比入口、依赖、端口与数据卷。 |
| `services/studio/studio/__main__.py`、`config.py`、`web/` | WebRTC 信令、会话路由、配置读取和浏览器页面。 |
| `services/studio/studio/session.py`、`media.py` | 接收麦克风音频、判定说话起止、调度单轮任务和发送音视频轨。 |
| `services/studio/studio/providers.py` | FunASR WebSocket、Qwen 流式 HTTP、TTS PCM 与 Renderer WAV/MP4 适配。 |
| `services/studio/studio/diagnostics.py` | 轮次阶段事件、耗时与 RTP 计数差值，写入可下载的 JSON。 |
| `services/{funasr,qwen,melotts,mosstts,kokoro,renderer}/` | 各独立模型服务及其启动或构建代码。 |

## 音视频流程与诊断

Studio 将麦克风音轨转成 16 kHz 单声道 PCM，有声后开启 FunASR 2pass 流式识别，停顿后等待离线终稿。默认 Demo 将 Qwen 的流式回复切成句段，首段 TTS PCM 就绪后开始播放，后续句段继续追加。其他默认视频入口接收完整回复后请求 TTS，累计约 120 ms PCM 即可安排回传。配置 Renderer 时，Studio 先合成整轮音频，再把 WAV 发给 Renderer 并等待视频。当前轮播放结束后才开始接收下一轮。各 Demo 实例最多在内存中缓存最近使用的 16 条合成结果，按文本复用，可包含单个句段。

网页展示各模块的实时状态和耗时、ICE、DTLS、RTT，以及麦克风上行、语音和视频下行的 RTP 丢包与抖动。每轮结束后 JSON 自动写入数据卷，含阶段事件和服务端 RTP 计数差值，可在网页选择历史轮次下载。识别和回复正文只在当前会话的实时页面中显示。

Windows 本机 Demo 和客户部署使用不同的 Compose 配置。客户环境按实际常用浏览器、网络和推理资源验收麦克风、音视频回传和会话诊断。
