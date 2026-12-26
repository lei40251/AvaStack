# Studio 文档

[项目首页](../README.md) · [服务端构建与运行](../services/studio/README.md) · [源码课程与学习进度](course/README.md)

## 部署与使用

| 任务 | 入口 |
| --- | --- |
| 在本机体验 | [准备环境、启停与页面操作](deployment.md#本机-docker-demo) · [制作头像](deployment.md#docker-头像制作) |
| 部署服务 | [Linux 正式部署](deployment.md#正式部署) · [离线交付](deployment.md#离线交付准备) |
| 接入电话 | [SIP 注册、静态 Trunk 与联调](sip.md) |
| 验证与排障 | [测试指南](testing.md) · [下载诊断包](deployment.md#弱网与诊断) · [音频弱网恢复](testing.md#音频弱网恢复) |

## 开发参考

- [外部 API](api.md) 介绍浏览器建连、会话控制和模型服务替换。
- [模块接口](modules.md) 说明内部调用顺序、队列、媒体轨和生命周期。
- [协议字段](protocols.md) 列出模型消息、SDP、RTP 和 RTCP 的格式。
- [诊断字典](diagnostics.md) 解释轮次快照、事件、耗时和抓包文件。
- [术语表](protocols.md#项目术语表) 收录会话、媒体和网络术语。

## 服务架构

Studio 负责连接和会话管理。对话模式调用语音识别、大语言模型和语音合成服务，原声直驱直接将用户音频送入渲染流程。两条路径都由 Studio 调度媒体回传。

[仓库目录与服务职责](../README.md#项目结构) · [Studio 源码导读](course/studio.md)

## 媒体链路

- **原声直驱**：上行转为 16 kHz 单声道 PCM，每 40 ms 对应一张口型帧。暂时没有上行 PCM 时用静音维持动作。音频按自己的播放时隙发出，上行 Opus 在 FEC 关闭时也使用乱序缓冲。
- **对话**：所有对话使用会话级 FunASR，在线结果用于字幕和插话，离线终稿提交一轮。配置实时 Renderer 时，待机送静音、播报送 TTS，打断后清理旧回复并回到动态待机。
- **兼容播放**：未配置实时 Renderer 时，按配置使用批量渲染或内置循环视频。

直驱以 **560 ms** 作为新建播放缓冲的目标，对话首轮的渲染缓冲目标为 **320 ms**。这些是服务端调度参数，端到端回传还包含传输、编解码和浏览器播放。

## 实验与联调记录

以下结果限于各自记录的版本和测试环境。

- [媒体联调](reports/media-integration.md) · [中文附和与打断识别实验](reports/easy-turn.md)
- [RTP 弱网基线](reports/rtp-baseline.md) → [视频发送与重传](reports/rtp-phase2.md) → [TWCC 与拥塞恢复](reports/rtp-phase3.md)
