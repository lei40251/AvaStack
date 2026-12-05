# WebRTC 输出轨与共享播放缓冲
# 以固定音视频节拍读取本轮结果，等待期间持续发送占位帧，播放完成后通知会话继续收音
import asyncio
from dataclasses import dataclass, field
from fractions import Fraction

from aiortc import MediaStreamTrack
from av import AudioFrame, VideoFrame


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


class StudioTrack(MediaStreamTrack):
    """按固定节拍发送媒体，等待回复时发送静音或黑帧。"""

    def __init__(self, session, kind, sample_rate=22050):
        super().__init__()
        self.session = session
        self.kind = kind
        # 音频时间基使用实际采样率，视频使用标准 90 kHz RTP 时钟
        self.rate = sample_rate if kind == "audio" else 90000
        # 音频每秒 50 帧、视频每秒 25 帧，两轨各自维护单调 PTS
        self.step = self.rate // (50 if kind == "audio" else 25)
        self.pts = 0
        self.next_at = None
        self.last_turn = None
        self.audio_index = 0

    async def recv(self):
        clock = asyncio.get_running_loop()
        now = clock.time()
        interval = self.step / self.rate
        self.next_at = now if self.next_at is None else max(self.next_at + interval, now)
        await asyncio.sleep(max(0, self.next_at - now))

        output = self.session.playback
        elapsed = clock.time() - output.starts if output else -1
        # 同一 Playback 同时控制音频与视频，音频结束事件决定本轮播放是否仍活跃
        active = output is not None and 0 <= elapsed and not output.audio_done.is_set()
        if active and self.last_turn != output.trace.identifier:
            self.last_turn = output.trace.identifier
            self.audio_index = 0
            output.trace.mark(f"media.{self.kind}_first_frame")

        if self.kind == "audio":
            frame = AudioFrame(format="s16", layout="mono", samples=self.step)
            frame.sample_rate = self.rate
            data = b""
            if active:
                available = len(output.pcm) - self.audio_index
                # 流式缓冲不足且尚未结束时暂不推进读取位置，留待后续数据补齐
                if available >= self.step * 2 or output.finished:
                    data = output.pcm[self.audio_index:self.audio_index + self.step * 2]
                    self.audio_index += len(data)
                    if output.finished and self.audio_index >= len(output.pcm):
                        output.audio_done.set()
                else:
                    # 缓冲暂时不足时补静音，保留尚未读取的 PCM。
                    output.underrun_frames += 1
            frame.planes[0].update(data.ljust(frame.planes[0].buffer_size, b"\0"))
        elif active:
            index = int(elapsed * output.video.fps)
            count = len(output.video.frames)
            index = index % count if output.video.loop else min(index, count - 1)
            frame = output.video.frames[index]
        else:
            frame = VideoFrame(480, 270, "yuv420p")
            for plane, fill in zip(frame.planes, (16, 128, 128)):
                plane.update(bytes([fill]) * plane.buffer_size)
        frame.pts = self.pts
        frame.time_base = Fraction(1, self.rate)
        self.pts += self.step
        return frame
