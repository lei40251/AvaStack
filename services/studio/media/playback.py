"""共享播放缓冲与流式音画时隙调度。

功能：Playback：共享播放缓冲与流式音画时隙调度。
上游：session/conversation.py。
下游：Python 标准库。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
from dataclasses import dataclass, field  # 标准库 dataclasses：数据类


# dataclass 自动生成构造函数，Playback 实例被同一轮的两个媒体轨共同读取
@dataclass
class Playback:
    """音频轨和视频轨共享的本轮播放状态。"""

    # starts 使用事件循环的单调时间；PCM 可为完整 bytes 或仍会追加的 bytearray
    starts: float
    pcm: bytes | bytearray
    video: object
    trace: object
    # finished 标记合成端已无后续数据；audio_done 通知播放端已消费完有效音频
    finished: bool = True
    # default_factory 每次构造创建独立 Event，避免不同会话意外共享同一个同步对象
    audio_done: asyncio.Event = field(default_factory=asyncio.Event)
    # 记录 PCM 临时不足而需要补静音的次数，供诊断分析播放连续性
    underrun_frames: int = 0
