"""Studio 与流式渲染器共享的音频格式、消息头和媒体时钟。"""

import struct

# 每条上行消息携带 20 ms 单声道 S16LE，渲染器每两条返回一组音画。
SAMPLE_RATE = 16000
PCM_CHUNK_BYTES = SAMPLE_RATE // 50 * 2

# 下行二进制消息依次包含大端序号、40 ms PCM 和 JPEG。
PAIR_HEADER = struct.Struct("!I")
MAX_PLAYOUT_PAIRS = 10
MAX_MESSAGE_BYTES = 1024 * 1024
VIDEO_CATCHUP_SLOTS = 1

# 音画配对每秒 25 组，视频轨按每秒 20 帧取样。
PAIR_FPS = 25
PAIR_SECONDS = 1 / PAIR_FPS
STREAM_VIDEO_FPS = 20
