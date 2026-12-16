# WebRTC 连接与传输

[connection.py](connection.py) 的 WebRTCConnection 对接会话所需的连接状态、RTP 快照与关闭接口。

协商策略看 [codec_policy.py](codec_policy.py)，上行解码看 [opus_receive.py](opus_receive.py) 和 [pcma_receive.py](pcma_receive.py)，下行发送看 [video_send.py](video_send.py)。部分扩展依赖 aiortc 私有接口，升级需复测。

[返回 Studio 模块索引](../README.md)
