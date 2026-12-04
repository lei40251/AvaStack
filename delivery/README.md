# xavatar-studio 交付备料

镜像、权重、校验清单和联调原始记录随独立交付资料提供。

日期 2026-12-04。目标平台为 Linux amd64。此目录是分项交付备料，尚未形成可以启动整套服务的客户发布包。

本机 Demo 的启动和操作见[项目 README](../README.md)。后续已使用 Chrome 的模拟麦克风输入跑通本机 Demo 的识别、回复、合成和媒体回传。Compose 网页联调记录（交付目录中的 `compose-web-e2e.json`）和实时多轮诊断（交付目录中的 `realtime-web-e2e.json`）可供复查。客户现场环境仍需单独验收。

| 组件 | 已准备和验证 | 仍缺 |
| --- | --- | --- |
| Studio / aiortc | 已离线构建 `xavatar-studio/studio:0.1.1`。断网检查确认内置 MP4 可解码和循环播放。基础镜像及运行时依赖版本可查清单。 | 目标客户机器的启动与运行验收。 |
| FunASR | 四组模型共 27 个文件已逐个核对 SHA-256。已单独构建并导出 `xavatar-studio/funasr:0.1.0-offline`，容器构建内动态链接检查通过。断网单容器启动用时 4.56 秒，模型初始化完成，WebSocket 返回 HTTP 101。 | 官方 0.1.13 镜像未拉取完成。候选镜像基于本地二进制和动态库重新封装，缺完整来源和第三方许可证材料，仍需识别请求和客户环境验收。候选单独留在内部备料中。 |
| CosyVoice 300M（已停用） | 断网单容器启动 17.5 秒，合成 2.229 秒 WAV。保留样音和验证记录。 | 专用模型归档已清理。 |
| MOSS-TTS-Nano | 两套 ONNX 权重共 18 个文件已按 ModelScope SHA-256 校验；适配层在本机完成真实合成与 HTTP PCM 接口验证。 | 镜像构建、容器启动与客户环境性能验收。 |
| Renderer | 已有渲染 HTTP 封装和 Dockerfile。 | 有商用授权的 Wav2Lip 运行时基础镜像、获授权的权重和人像素材。最终镜像尚未构建。 |
| Qwen | Studio 已配置云端或兼容服务的接口。 | 客户的 DashScope 密钥，或客户本地 LLM 地址与模型标识。密钥由现场提供。 |
| Caddy / coturn | 两个可选镜像已导出，标签已核对。 | 客户现场域名、证书及访问配置。需要 TURN 时另备中继地址和共享密钥。 |

## 归档

- `studio-demo-image.tar` 是含内置演示视频的 Studio 0.1.1 镜像，用 `docker load -i studio-demo-image.tar` 导入。

- `cosyvoice-image.tar` 为当前本地 Qwen 所用的 CPU 运行镜像归档，可用 `docker load -i` 导入。
- `cosyvoice-smoke.wav` 和 `cosyvoice-smoke.json` 是断网单服务合成产物。
- `moss-model.manifest.json` 记录 MOSS-TTS-Nano ONNX 两套仓库的逐文件 SHA-256；权重放在 `models/mosstts/`，运行包放在 `services/mosstts/wheels/`。

- `deploy-files.tar.gz` 含保留的 MeloTTS、Kokoro、MOSS 和本地 Qwen 的 Compose 配置、部署脚本与构建源码。权重和离线依赖包需另行准备。
- `images.tar.gz` 含旧版 Studio 0.1.0、Caddy 和 coturn 的完整镜像层。归档内标签与镜像清单一致。
- `funasr-models.tar.gz` 展开后直接放入部署根目录下的 `models/funasr/`。内外两份模型清单一致，27 个模型及配套文件均已逐个复核。
- `funasr-candidate-image.tar.gz` 是独立的内部候选归档。预验收时设置 `FUNASR_IMAGE=xavatar-studio/funasr:0.1.0-offline` 即可让 Compose 选择该候选。
- `SHA256SUMS` 覆盖以上归档和清单。接收方可在本目录执行 `sha256sum -c SHA256SUMS`。

备料阶段完成了构建检查、归档核对和校验。FunASR 候选镜像的断网单容器验证覆盖启动和 WebSocket 握手，记录见 `funasr-startup.json` 和 `funasr-startup.log`。CosyVoice 300M 的断网单容器验证覆盖语音合成。FunASR 模型与候选二进制从只读本机缓存取得，镜像和模型归档可独立存放。


CosyVoice 的 SFT 文件来自 ModelScope 的 `iic/CosyVoice-300M-SFT`，使用官方文件修订号与 SHA-256。CPU 基础镜像通过华为云 SWR 取得并核对原始 PyTorch 摘要。源码提交号、镜像摘要与各文件校验值随包提供。
