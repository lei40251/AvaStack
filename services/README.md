# 服务源码

| 目录 | 职责 |
| --- | --- |
| `studio/` | 浏览器入口、会话管理及服务调用；`rtc/` 处理媒体协议、纠错和诊断，`web/` 是前端，`assets/` 是内置素材 |
| `funasr/` | 官方 ASR 镜像的启动适配及离线构建 |
| `qwen/` | 本地 LLM HTTP 服务 |
| `melotts/`、`mosstts/`、`kokoro/` | 三种独立 TTS 服务；MOSS 的 `runtime/` 是实际使用的推理代码 |
| `common/tts/` | 三个 TTS 共用的 HTTP 与 PCM 转换代码，通过 Docker additional_contexts 复制到镜像 |
| `renderer/` | 可选口型视频渲染服务 |

各服务保留独立构建上下文；`wheels/` 是离线构建输入，不能作为缓存随意删除

接口与处理过程见 [媒体链路与接口](../README.md#媒体链路与接口)，流式边界及默认设置见 [延迟说明](../README.md#流式边界与延迟优化) 与 [正式部署](../README.md#正式部署)。RTC 各文件职责见 [弱网能力](../README.md#弱网能力)。

详细参数文档（[完整索引](../docs/README.md)）：

- [模块间接口与参数](../docs/module-interfaces.md)
- [外部对接接口与参数](../docs/external-api.md)
