# 公共媒体接口与播放

[connection.py](connection.py) 定义 MediaConnection 协议，供会话查询连接状态、读取 RTP 统计和关闭连接。[echo.py](echo.py) 处理播放回声。

[tracks.py](tracks.py) 中 StudioTrack.recv() 向发送器提供音频或视频帧。阅读 [playback.py](playback.py) 中的 Playback 和 recv_direct() 时关注共用时钟、时隙选择与迟到帧处理。

[返回 Studio 模块索引](../README.md)
