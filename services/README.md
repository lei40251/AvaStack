# 服务源码

| 目录 | 职责 |
| --- | --- |
| [studio/](studio/README.md) | WebRTC 信令、会话编排、原声直驱和对话；`rtc/` 处理媒体协议，`web/` 和 `assets/` 提供页面及示例录音 |
| `studio/renderer/wav2lip_renderer.py` | OpenVINO 实时 Renderer，提供直驱及会话级对话渲染 |
| `renderer/` | 可选批量口型视频渲染服务 |
| `funasr/`、`qwen/` | ASR 启动适配与本地 LLM 服务 |
| `melotts/`、`mosstts/`、`kokoro/` | 三种独立 TTS 服务，复用 `common/tts/` 的 HTTP 与 PCM 转换代码 |

各服务保留独立的构建上下文。 `wheels/` 是离线构建输入。启动方式见 [项目 README](../README.md)，接口见 [文档索引](../docs/README.md)。
