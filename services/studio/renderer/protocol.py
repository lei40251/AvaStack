"""Studio 与流式渲染器共享的音频格式、消息头和媒体时钟。

功能：定义 Studio 与流式 Renderer 共用的协议常量（采样率、消息头、帧率、块大小）。
上游：api/webrtc.py、media/tracks.py、renderer/*、sip/media.py。
下游：无项目内导入（仅标准库 struct）。
"""

import struct  # 标准库 struct：二进制打包/解包

# 每条上行消息携带 20 ms 单声道 S16LE，渲染器每两条返回一组音画。
SAMPLE_RATE = 16000
# 16000Hz 每秒50块，每块320样本，每样本2字节，因此 PCM_CHUNK_BYTES=640
PCM_CHUNK_BYTES = SAMPLE_RATE // 50 * 2

# 下行二进制消息依次包含大端序号、40 ms PCM 和 JPEG。
# struct 的 ! 表示网络字节序（大端），I 为32位无符号整数；序号占4字节
PAIR_HEADER = struct.Struct("!I")
# 限制未来缓冲数量和单条 WS 消息体积，允许视频轨最多追赶1个发送时隙
MAX_PLAYOUT_PAIRS = 10
MAX_MESSAGE_BYTES = 1024 * 1024
VIDEO_CATCHUP_SLOTS = 1

# 音画配对每秒 25 组，视频轨按每秒 20 帧取样。
PAIR_FPS = 25
# 25配对/秒即40ms/组；一个音画配对包含两块20ms音频，视频下行另按20fps抽样
PAIR_SECONDS = 1 / PAIR_FPS
STREAM_VIDEO_FPS = 20
