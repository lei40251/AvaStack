"""共享播放缓冲与流式音画时隙调度。"""

import asyncio
from dataclasses import dataclass, field
from fractions import Fraction

from av import VideoFrame

from ..renderer.protocol import PAIR_FPS, PCM_CHUNK, STREAM_VIDEO_FPS

DIRECT_VIDEO_LATE_SLOTS = 2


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


class StreamPlaybackMixin:
    async def recv_direct(self):
        clock = asyncio.get_running_loop()
        stream = self.output_stream
        now = clock.time()
        if stream.origin is None:
            stream.origin = now
        interval = self.step / self.rate
        audio = self.kind == "audio"
        # 只移动视频发送时刻，音视频仍使用相同的媒体时隙。
        phase = stream.origin + (0 if audio else stream.video_delay)
        catchup = int(self.session.direct is None) if audio else self.video_catchup_slots
        tick = max(self.direct_tick, int((now - phase) / interval) - catchup)
        await asyncio.sleep(max(0, phase + tick * interval - now))
        slot = tick // 2 if audio else tick * PAIR_FPS // STREAM_VIDEO_FPS
        pair = stream.pairs.get(slot)
        if not audio and self.session.direct is not None and (pair is None or pair[1] is None):
            # 轻微迟到的口型仍可播放，避免连续重复同一张画面。
            earliest = max(self.direct_video_slot + 1, slot - DIRECT_VIDEO_LATE_SLOTS)
            for candidate in range(slot - 1, earliest - 1, -1):
                late_pair = stream.pairs.get(candidate)
                if late_pair is not None and late_pair[1] is not None:
                    slot, pair = candidate, late_pair
                    stream.late_video_frames += 1
                    break
        reply = pair[2] if pair and self.session.direct is None else None
        trace = reply.trace if reply is not None else None
        if trace and self.last_turn != trace.identifier:
            self.last_turn = trace.identifier
            trace.mark(f"media.{self.kind}_first_frame")
        if reply is not None and reply.voiced_slot is not None:
            if audio and tick == reply.voiced_slot * 2 + reply.voiced_half:
                trace.mark("media.audio_first_voiced_pair")
            if not audio and slot >= reply.voiced_slot and self.voiced_video_turn != trace.identifier:
                self.voiced_video_turn = trace.identifier
                trace.mark("media.video_first_voiced_pair")
        if audio:
            offset = tick % 2 * PCM_CHUNK
            pcm = pair[0][offset:offset + PCM_CHUNK] if pair else b""
            frame = self.audio_frame(pcm)
        elif pair and pair[1] is not None:
            frame = pair[1]
            self.direct_video_slot = slot
            self.direct_video_hold = 0
            self.direct_last_video = frame
            if reply is None and self.session.direct is None:
                self.direct_idle_video = frame
        elif self.direct_last_video is not None and (
            self.session.direct is not None
            or (stream.reply is not None and self.last_turn == stream.reply.trace.identifier)
        ):
            # 仍按当前时隙发帧，Renderer 恢复后直接播放新配对。
            frame = self.direct_last_video
            stream.held_video_frames += 1
            if self.session.direct is not None:
                self.direct_video_hold += 1
                stream.longest_video_hold = max(stream.longest_video_hold, self.direct_video_hold)
        elif self.direct_idle_video is not None:
            frame = self.direct_idle_video
        elif getattr(self.session, "idle_video", None) is not None:
            self.direct_last_video = None
            frame = self.session.idle_video
        else:
            frame = VideoFrame(320, 180, "yuv420p")
            for plane, fill in zip(frame.planes, (16, 128, 128)):
                plane.update(bytes([fill]) * plane.buffer_size)
        frame.pts = tick * self.step
        frame.time_base = Fraction(1, self.rate)
        self.direct_tick = tick + 1
        return frame
