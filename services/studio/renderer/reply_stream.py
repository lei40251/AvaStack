"""合成语音的重采样、音画配对与回复播放。"""

import asyncio
from dataclasses import dataclass, field

from av import AudioFrame, AudioResampler

from .direct_stream import DirectStream
from .protocol import (
    MAX_PLAYOUT_PAIRS,
    PAIR_FPS,
    PAIR_SECONDS,
    PCM_CHUNK_BYTES,
    SAMPLE_RATE,
)

MAX_PENDING = 8
PLAYOUT_LEAD_SLOTS = 4
FIRST_REPLY_LEAD_SLOTS = 8
REPLY_PLAYOUT_PAIRS = MAX_PLAYOUT_PAIRS + FIRST_REPLY_LEAD_SLOTS - PLAYOUT_LEAD_SLOTS


@dataclass
class RenderedReply:
    trace: object
    pcm: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4))
    rendered: asyncio.Event = field(default_factory=asyncio.Event)
    input_ended: bool = False
    failed: bool = False
    frames: int = 0
    tail: int | None = None
    voiced_slot: int | None = None
    voiced_half: int = 0

    async def enqueue(self, audio):
        pending = bytearray()
        async for chunk in audio:
            pending.extend(chunk)
            while len(pending) >= 2 * PCM_CHUNK_BYTES:
                await self.pcm.put(bytes(pending[:2 * PCM_CHUNK_BYTES]))
                del pending[:2 * PCM_CHUNK_BYTES]
        if pending:
            await self.pcm.put(bytes(pending).ljust(2 * PCM_CHUNK_BYTES, b"\0"))
        await self.pcm.put(None)


@dataclass
class ReplyStream(DirectStream):
    """保持待机画面和回复使用同一个 Renderer 会话与播放时钟。"""

    pending_limit = MAX_PENDING

    reply: RenderedReply | None = None
    tail: int | None = None
    first_reply_started: bool = False

    async def audio(self):
        clock = asyncio.get_running_loop()
        deadline = clock.time()
        silence = bytes(2 * PCM_CHUNK_BYTES)
        while True:
            await asyncio.sleep(max(0, deadline - clock.time()))
            deadline = max(deadline + PAIR_SECONDS, clock.time() + PAIR_SECONDS / 2)
            reply = self.reply
            if reply is not None and not reply.input_ended and not reply.pcm.empty():
                pcm = reply.pcm.get_nowait()
                if pcm is not None:
                    yield pcm, reply, False, None
                    continue
                reply.input_ended = True
                yield silence, reply, True, None
                continue
            yield silence, None, False, None

    def stop_reply(self, reply):
        if reply is not None and self.reply is reply:
            self.reply = None
            for slot in [slot for slot, pair in self.pairs.items() if pair[2] is reply]:
                del self.pairs[slot]

    async def accept(self, pcm, picture, reply, ending, _slot):
        clock = asyncio.get_running_loop()
        if self.origin is None:
            self.origin = clock.time()
        starts_reply = reply is not None and not ending and reply.tail is None
        lead = PLAYOUT_LEAD_SLOTS if self.first_reply_started else FIRST_REPLY_LEAD_SLOTS
        while reply is None or self.reply is reply:
            current = int((clock.time() - self.origin) * PAIR_FPS)
            # 冷启动后即使待机已经耗掉余量，首句也要先留出足够的口型帧缓冲。
            earliest = current + (lead if self.tail is None or starts_reply else 1)
            slot = earliest if self.tail is None else max(self.tail + 1, earliest)
            while self.pairs and next(iter(self.pairs)) < current - 3:
                self.pairs.popitem(last=False)
            if slot <= current + FIRST_REPLY_LEAD_SLOTS + 1 and len(self.pairs) < REPLY_PLAYOUT_PAIRS:
                break
            await asyncio.sleep(0.02)
        else:
            return
        self.tail = slot
        if ending:
            reply.trace.mark("render.end", frames=reply.frames)
            reply.rendered.set()
            reply = None
        if starts_reply:
            self.first_reply_started = True
            reply.trace.mark("render.first_frame")
            reply.trace.mark("media.start")
            reply.trace.status = "playing"
        if reply is not None and reply.voiced_slot is None:
            for half in range(2):
                samples = memoryview(pcm[half * PCM_CHUNK_BYTES:(half + 1) * PCM_CHUNK_BYTES]).cast("h")
                if max(map(abs, samples)) > 230:
                    reply.voiced_slot = slot
                    reply.voiced_half = half
                    break
        if reply is not None:
            reply.tail = slot
            reply.frames += 1
        self.pairs[slot] = (pcm, picture, reply)
        self.received += 1

    async def play_to_end(self, reply):
        await reply.rendered.wait()
        if reply.failed or reply.tail is None:
            raise ValueError("Renderer returned no reply frames")
        end = self.origin + (reply.tail + 1) * PAIR_SECONDS + self.video_delay
        await asyncio.sleep(max(0, end - asyncio.get_running_loop().time()))
        if reply.failed:
            raise ValueError("Renderer disconnected during playback")


async def resample_reply(queue, rate):
    resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    remainder = b""
    while (chunk := await queue.get()) is not None:
        data = remainder + chunk
        size = len(data) // 2 * 2
        remainder = data[size:]
        if size:
            frame = AudioFrame(format="s16", layout="mono", samples=size // 2)
            frame.sample_rate = rate
            plane = frame.planes[0]
            plane.update(data[:size].ljust(plane.buffer_size, b"\0"))
            for output in resampler.resample(frame):
                yield bytes(output.planes[0])[:output.samples * 2]
    for output in resampler.resample(None):
        yield bytes(output.planes[0])[:output.samples * 2]
