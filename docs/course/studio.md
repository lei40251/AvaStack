# Studio 源码学习指南

从 [Studio 入口](../../services/studio/README.md) 了解启动方式。建议先沿一次对话跟踪音频和文本，再读直驱、SIP 和诊断分支。

## api HTTP 与信令入口

[app.py](../../services/studio/api/app.py) 的 create_app() 注册路由，应用生命周期负责初始化模型客户端和会话管理器。

[avatar.py](../../services/studio/api/avatar.py) 处理素材列表和上传，[diagnostics.py](../../services/studio/api/diagnostics.py) 提供诊断查询与下载。

从 [webrtc.py](../../services/studio/api/webrtc.py) 的 offer() 跟踪 SDP 协商、上行音轨回调和下行 StudioTrack 注册。静态页面来自 [web](../../services/studio/web)，示例音频来自 assets。

## session 会话与对话轮次

[session_manager.py](../../services/studio/session/session_manager.py) 的 SessionManager 管理并发上限、创建与回收。[session.py](../../services/studio/session/session.py) 中 Session 对应一次连接，[turn.py](../../services/studio/session/turn.py) 中 Turn 对应一轮对话。

从 [audio_input.py](../../services/studio/session/audio_input.py) 的 receive() 跟踪音频输入，在 Session.on_asr_segment() 看分段和打断，再读 [conversation.py](../../services/studio/session/conversation.py) 的 process_turn() 和 stream_reply()。插话看 interrupt_reply()，断开看 close()。原声直驱走 receive_direct()。

## rtc WebRTC 连接与传输

[connection.py](../../services/studio/rtc/connection.py) 的 WebRTCConnection 对接会话所需的连接状态、RTP 快照与关闭接口。

连接级抓包与信令记录见 [capture.py](../../services/studio/rtc/capture.py)。协商策略看 [codec_policy.py](../../services/studio/rtc/codec_policy.py)，上行解码看 [opus_receive.py](../../services/studio/rtc/opus_receive.py) 和 [pcma_receive.py](../../services/studio/rtc/pcma_receive.py)，下行发送看 [video_send.py](../../services/studio/rtc/video_send.py)。部分扩展依赖 aiortc 私有接口，升级需复测。

## sip SIP 电话接入

[signaling.py](../../services/studio/sip/signaling.py) 通过 PJSUA2 处理呼叫和挂断。[media.py](../../services/studio/sip/media.py) 负责媒体协商及收发，与 WebRTC 复用 Session。

先读 SipCall 的回调和 select_media()，再跟踪 SipMedia 的资源释放。信令需要可选依赖 pjsua2，见 [SIP 接入说明](../sip.md)。

## media 公共媒体接口与播放

[connection.py](../../services/studio/media/connection.py) 定义 MediaConnection 协议，供会话查询连接状态、读取 RTP 统计和关闭连接。[echo.py](../../services/studio/media/echo.py) 处理播放回声。

[tracks.py](../../services/studio/media/tracks.py) 中 StudioTrack.recv() 向发送器提供音频或视频帧。普通播放状态见 [playback.py](../../services/studio/media/playback.py) 的 Playback。流式播放看 StudioTrack.recv_stream_frame() 如何选择时隙和处理迟到帧。

## providers 模型服务客户端

[model_clients.py](../../services/studio/providers/model_clients.py) 中 ModelClients 封装 ASR、LLM、TTS 和整轮渲染请求，调用异常通过 ProviderError 传递。

按 [asr_client.py](../../services/studio/providers/asr_client.py) 的识别结果、[llm_client.py](../../services/studio/providers/llm_client.py) 的流式分句、[tts_client.py](../../services/studio/providers/tts_client.py) 的语音合成顺序阅读。[renderer_client.py](../../services/studio/providers/renderer_client.py) 处理待机画面和整轮渲染，[errors.py](../../services/studio/providers/errors.py) 定义服务异常。

ASR 输入为 16 kHz 单声道 S16LE，TTS 输出按配置采样率解释。详见 [服务接口](../modules.md)。

## renderer 流式驱动与口型渲染

[protocol.py](../../services/studio/renderer/protocol.py) 定义流式消息格式、音频块大小与音画节拍。

[direct_stream.py](../../services/studio/renderer/direct_stream.py) 中 DirectStream 处理原声直驱，[reply_stream.py](../../services/studio/renderer/reply_stream.py) 中 ReplyStream 处理合成语音。两者把音频与返回的口型画面配对，供媒体轨读取。

[wav2lip_renderer.py](../../services/studio/renderer/wav2lip_renderer.py) 运行独立的 OpenVINO 渲染服务。启动命令见 [Studio 入口](../../services/studio/README.md)。

## avatar 数字人素材管理

[assets.py](../../services/studio/avatar/assets.py) 处理照片和视频输入。create_avatar() 组织素材预处理、外部生成与校验。

先读 normalize_input()，再看 create_avatar() 如何使用 xavatar_root 和目标目录。默认数字人库位于 services/studio/assets/avatars/。Docker 通过 [s3fd.py](../../services/studio/avatar/s3fd.py) 准备并校验权重，照片和视频沿用 Windows 的生成流程。见[构建与使用](../deployment.md#docker-头像制作)。

## diagnostics 轮次诊断与统计

[trace.py](../../services/studio/diagnostics/trace.py) 中 Trace 记录识别、生成、合成、渲染与媒体事件。[statistics.py](../../services/studio/diagnostics/statistics.py) 中的 rtp_delta() 对比前后两次 RTP 快照。

定位延迟时对照 [诊断字段](../diagnostics.md) 查看各阶段时间。服务端首帧时间不代表浏览器实际播放时间。

## web Demo 浏览器前端

[index.html](../../services/studio/web/index.html) 提供页面，[studio.css](../../services/studio/web/studio.css) 定义布局和主题，[client.js](../../services/studio/web/client.js) 处理麦克风采集、WebRTC 协商、远端播放和会话控制。

从 getUserMedia()、addTrack() 和 createOffer() 跟到 /api/rtc，服务端由 [api/app.py](../../services/studio/api/app.py) 接收。
