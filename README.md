# xavatar-studio

Studio 通过 WebRTC 接收浏览器音频，支持原声直驱和语音对话。对话使用 FunASR、兼容 OpenAI 的 LLM 和 TTS，可接入 Wav2Lip Renderer 回传动态待机与口型画面。

## 本机 Demo

打开 [Studio Demo](http://127.0.0.1:29500/)，默认进入对话模式。

| 模式 | 用法 |
| --- | --- |
| 对话 | 连接麦克风后说话，停顿后自动提交，回复播完继续听。播报期间可插话。识别与回复字幕显示在右栏。 |
| 原声直驱 | 戴耳机连接麦克风，看到「可以说话」后开口。Studio 回传原声与口型画面。 |
| 示例录音 | 点击「输入示例录音」使用当前模式的 MP3。直驱连续送入带停顿的录音，对话等上一轮处理结束再送下一句。 |

对话默认使用 MeloTTS。在「语音引擎」可选择已配置的 MOSS 或 Kokoro，重新连接后生效。弱网模拟默认关闭，编码与纠错选项随下次连接应用。

### 启动

本机 29500 的 Studio 和 OpenVINO Renderer 原生运行在 Windows。需要 Compose 模型服务时，在 WSL 仓库根目录执行：

```bash
bash bin/tts-groups check
bash bin/tts-groups start
```

脚本启动 FunASR、本地 Qwen、三种 TTS 与语音转发，不启动独立网页入口，也不自动构建或下载镜像。缺镜像可用 `bash bin/tts-groups build <服务名>` 补齐。查状态或停止用 `status`、`logs`、`stop`。旧容器网页仍保留在 `legacy-ui` profile，`compose.direct.yaml` 是独立模拟 Renderer 的测试入口，也占用 29500。

原生 Renderer 需要准备 OpenVINO GPU 环境、INT8 权重及含 `full_imgs`、`face_imgs`、`coords.pkl` 的头像目录，脸部裁图为 256×256。将 `services` 加入 `PYTHONPATH`，按顺序启动下面两个进程：

```powershell
python -m studio.wav2lip_renderer <INT8-XML> <头像目录> --port 29521
python -m studio
```

启动 Studio 前，设置 `STUDIO_PORT=29500`、`STUDIO_DEMO_MODE_PICKER=1`、`STUDIO_ASR_SESSION_STREAMING=1`、`STUDIO_DIRECT_RENDER_URL=ws://127.0.0.1:29521/stream`。配置原生进程可达的 `ASR_URL`、`LLM_BASE_URL`、`LLM_MODEL`、`TTS_URL` 和可写的 `STUDIO_DATA_DIR`。MeloTTS 使用 `TTS_SPEAKER=ZH`、`TTS_SAMPLE_RATE=22050`。Compose 转发可用于 `STUDIO_TTS_MOSS_URL=http://127.0.0.1:29608` 和 `STUDIO_TTS_KOKORO_URL=http://127.0.0.1:29609`。

Demo 的「头像」区可从单人正面 JPG、PNG、MP4、MOV 或 WebM 制作头像。照片和视频均调用 xavatar 原有的 `avatars.wav2lip.genavatar_ext`，使用 S3FD 生成人脸裁图。默认使用同级的 `xavatar` 仓库，可通过 `--xavatar-root` 指定其他路径。头像制作需要 PyTorch、OpenCV、Pillow、tqdm 和 S3FD 权重。可通过 `--xavatar-python` 指定独立的 xavatar Python 环境；Renderer 仍需 Pillow 来校正上传照片的方向。

文件需小于 32 MB，视频最长 10 秒。视频按 25 fps 处理，CPU 制作可能需要几分钟。生成的头像默认写入项目的 `services/studio/assets/avatars/`，提交时可将完整头像目录与代码一起纳入 Git。可通过 `--avatar-library` 指定其他目录。头像库最多保存 20 个新头像。

下拉框在连接前选择。新头像制作成功后自动选中，可用于原声直驱和流式对话。当前会话要换头像时，先断开再连接。默认头像和新头像共用启动时加载的 INT8 模型。

用 [Studio 健康检查](http://127.0.0.1:29500/healthz) 确认 HTTP 入口，再用示例录音确认完整媒体链路。

## 正式部署

基础部署使用 [compose.yaml](compose.yaml)，默认端口 29400，采用 Linux host 网络，并将宿主机 `state/studio/` 挂载为容器的 `/data`。

```bash
# 首次部署时准备 .env、模型、镜像和密钥
bash bin/studio check
bash bin/studio start
```

从 [.env.example](.env.example) 准备新环境的配置。云端 Qwen 密钥放在 `secrets/qwen_api_key`。已有兼容 LLM 可设置 `LLM_BASE_URL` 和 `LLM_MODEL`。远程浏览器访问需准备 HTTPS、允许的 Origin 和可达的 ICE/TURN，配置示例见 [Caddyfile](deploy/Caddyfile) 和 [TURN 配置](deploy/turnserver.conf.example)。

### 独立本地 Qwen 部署

[compose.local-llm.yaml](compose.local-llm.yaml) 将本地 CPU Qwen 接到正式 Studio，入口为 29401。启动、构建和停止均使用同一文件组合：

```bash
docker compose -f compose.yaml -f compose.local-llm.yaml up -d --no-build --pull never
```

### 正式部署的分句流水配置

| 变量 | 基础 Compose 默认值 | 用途 |
| --- | --- | --- |
| `STUDIO_TTS_SENTENCE_STREAMING` | `1` | 兼容循环视频路径按句合成 |
| `STUDIO_TTS_CACHE_SIZE` | `0` | TTS 结果缓存条数，上限 32 |
| `STUDIO_DIRECT_RENDER_URL` | 空 | 会话级 Renderer WebSocket |
| `STUDIO_RENDER_REPLY_STREAMING` | `1` | 配置上述 WebSocket 后，对话走会话级渲染和分句 TTS |
| `RENDER_URL` | 空 | 可选批量口型渲染 HTTP 地址，兼容路径按轮处理 |
| `STUDIO_OPUS_FEC` | `1` | Opus 带内 FEC，实际发送需对端协商 |
| `STUDIO_RTC_DIAGNOSTICS` | `0` | 明文媒体抓包开关 |

环境变量改动通过重新创建使用该配置的容器应用。源码改动需要相应的新镜像。离线准备见 [交付说明](delivery/README.md)。

## 媒体链路与接口

- **原声直驱**：上行转为 16 kHz 单声道 PCM，每 40 ms 对应一张口型帧。暂时没有上行 PCM 时用静音维持动作。音频按自己的播放时隙发出，上行 Opus 在 FEC 关闭时也使用乱序缓冲。
- **对话**：启用会话级 FunASR 时，在线结果用于字幕和插话，离线终稿提交一轮。配置实时 Renderer 时，待机送静音、播报送 TTS，打断后清理旧回复并回到动态待机。
- **兼容播放**：未配置实时 Renderer 时，按配置使用批量渲染或内置循环视频。

直驱以 **560 ms** 作为新建播放缓冲的目标，对话首轮的渲染缓冲目标为 **320 ms**。这些是服务端调度参数，端到端回传还包含传输、编解码和浏览器播放。

## 弱网与诊断

网页「抓包与日志」下载会话 ZIP。活动会话下载前先断开；ZIP 包含已落盘的诊断文件。轮次列表和单轮 JSON 仍可通过 HTTP API 读取。正式部署的数据在 `state/studio/`，原生 Demo 使用 `STUDIO_DATA_DIR`。

开启 `STUDIO_RTC_DIAGNOSTICS=1` 后，可记录 PCAPNG、Offer/Answer SDP、信令日志及 manifest。明文文件可能含媒体和协商信息。[诊断字段](docs/trace-schema.md) · [音频弱网说明](docs/audio-resilience.md)

## 文档与测试

- [接口文档索引](docs/README.md)
- [服务源码说明](services/README.md)
- [测试入口](tests/README.md)
