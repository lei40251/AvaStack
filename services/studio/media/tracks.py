"""下行媒体轨、音频帧构造与普通播放。"""

import asyncio
from audioop import max as pcm_peak, mul
from fractions import Fraction

from aiortc import MediaStreamTrack
from av import AudioFrame, VideoFrame

from ..renderer.direct import PAIR_FPS, STREAM_VIDEO_FPS, VIDEO_CATCHUP_SLOTS
from .playback import DIRECT_VIDEO_LATE_SLOTS, Playback, StreamPlaybackMixin


class StudioTrack(StreamPlaybackMixin, MediaStreamTrack):
    """按固定节拍发送媒体，等待回复时发送静音或黑帧。"""

    def __init__(self, session, kind, sample_rate=22050, *, gain=1.0):
        super().__init__()
        self.session = session
        self.echo = getattr(session, "echo", None)
        self.kind = kind
        self.gain = gain
        # 音频时间基使用实际采样率，视频使用标准 90 kHz RTP 时钟
        self.rate = sample_rate if kind == "audio" else 90000
        self.output_stream = session.direct or getattr(session, "reply_stream", None)
        # 流式视频每秒 20 帧，沿用 40 ms 音画配对；音频每秒 50 帧。
        video_fps = STREAM_VIDEO_FPS if self.output_stream is not None else PAIR_FPS
        self.step = self.rate // (50 if kind == "audio" else video_fps)
        self.pts = 0
        self.next_at = None
        self.last_turn = None
        self.voiced_video_turn = None
        self.audio_index = 0
        self.direct_tick = 0
        self.video_catchup_slots = VIDEO_CATCHUP_SLOTS
        self.direct_video_slot = -1
        self.direct_video_hold = 0
        self.direct_last_video = None
        self.direct_idle_video = None

    def audio_frame(self, data):
        frame = AudioFrame(format="s16", layout="mono", samples=self.step)
        frame.sample_rate = self.rate
        if data and self.gain != 1.0:
            data = mul(data, 2, min(self.gain, 30000 / max(1, pcm_peak(data, 2))))
        pcm = data.ljust(self.step * 2, b"\0")
        if self.echo is not None:
            self.echo.remember(pcm, self.rate)
        frame.planes[0].update(pcm.ljust(frame.planes[0].buffer_size, b"\0"))
        return frame

    async def recv(self):
        if self.output_stream is not None:
            return await self.recv_direct()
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
            frame = self.audio_frame(data)
        elif active:
            index = int(elapsed * output.video.fps)
            count = len(output.video.frames)
            index = index % count if output.video.loop else min(index, count - 1)
            frame = output.video.frames[index]
        elif self.session.idle_video is not None:
            frame = self.session.idle_video
        else:
            frame = VideoFrame(480, 270, "yuv420p")
            for plane, fill in zip(frame.planes, (16, 128, 128)):
                plane.update(bytes([fill]) * plane.buffer_size)
        frame.pts = self.pts
        frame.time_base = Fraction(1, self.rate)
        self.pts += self.step
        return frame
