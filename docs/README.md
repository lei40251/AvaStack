# 接口文档

启动项目请看[快速启动](../README.md#快速启动)。Windows 本机 Demo 默认使用 `29500`，Linux 正式部署默认使用 `29400`。

| 文档 | 内容 |
| --- | --- |
| [外部对接](external-api.md) | WebRTC 建连、直驱与对话、状态、日志下载、模型服务替换 |
| [模块接口](module-interfaces.md) | Studio 内部编排、队列、媒体轨和生命周期 |
| [协议参考](protocol-reference.md) | FunASR、LLM、TTS、Renderer 与 RTP/RTCP 消息 |
| [诊断字典](trace-schema.md) | 直驱与对话 trace、阶段事件、诊断 ZIP 和 RTC 记录 |
| [音频弱网](audio-resilience.md) | RED、Opus FEC、PLC 与抓包排查 |
| [术语表](glossary.md) | 媒体与协商术语 |
| [联调记录](media-integration.md) | 2026-12-06 测试范围与结果 |

验证方式见 [测试说明](../tests/README.md)。接口默认值以代码与实际 Compose 组合为准。
