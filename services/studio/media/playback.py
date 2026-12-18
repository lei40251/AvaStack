"""共享播放缓冲与流式音画时隙调度。"""

import asyncio
from dataclasses import dataclass, field


@dataclass
class Playback:
    """音频轨和视频轨共享的本轮播放状态。"""

    starts: float
    pcm: bytes | bytearray
    video: object
    trace: object
    finished: bool = True
    audio_done: asyncio.Event = field(default_factory=asyncio.Event)
    underrun_frames: int = 0
