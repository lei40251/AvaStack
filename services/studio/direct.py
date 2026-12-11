"""原声直驱的 Renderer 协议与共享播放时钟。"""

import asyncio
import logging
import struct
from collections import OrderedDict
from dataclasses import dataclass, field

from aiohttp import ClientWSTimeout, WSMsgType
from av import AudioFrame, AudioResampler, CodecContext, Packet

LOG = logging.getLogger(__name__)
RATE = 16000
PCM_CHUNK = RATE // 50 * 2
PAIR_HEADER = struct.Struct("!I")
MAX_PENDING = 8
MAX_PLAYOUT_PAIRS = 10
MAX_MESSAGE = 1024 * 1024
VIDEO_CATCHUP_SLOTS = 1
PLAYOUT_LEAD_SLOTS = 4
FIRST_REPLY_LEAD_SLOTS = 8
REPLY_PLAYOUT_PAIRS = MAX_PLAYOUT_PAIRS + FIRST_REPLY_LEAD_SLOTS - PLAYOUT_LEAD_SLOTS
# 渲染窗口需要 6 个时隙，另留 2 个时隙让输入和推理并行。
DIRECT_PENDING = 8
# 预留浏览器上行抖动及本机编码竞争的余量，音频和口型共用此延迟。
DIRECT_LEAD_SLOTS = 14
MAX_DIRECT_PAIRS = MAX_PLAYOUT_PAIRS + DIRECT_LEAD_SLOTS
INPUT_GAP_SECONDS = 0.16
PAIR_FPS = 25
PAIR_SECONDS = 1 / PAIR_FPS
STREAM_VIDEO_FPS = 20


@dataclass
class DirectStream:
    pending_limit = DIRECT_PENDING

    origin: float | None = None
    next_slot: int = 0
    pairs: OrderedDict = field(default_factory=OrderedDict)
    received: int = 0
    dropped: int = 0
    held_video_frames: int = 0
    longest_video_hold: int = 0
    late_video_frames: int = 0
    idle_input_pairs: int = 0
    live_input_pairs: int = 0
    state: str = "waiting"
    video_delay: float = 0

    def publish_audio(self, pcm):
        now = asyncio.get_running_loop().time()
        if self.origin is None:
            self.origin = now
        current = int((now - self.origin) * PAIR_FPS)
        retain_slots = 1 + VIDEO_CATCHUP_SLOTS + int(self.video_delay * PAIR_FPS)
        while self.pairs and next(iter(self.pairs)) < current - retain_slots:
            self.pairs.popitem(last=False)
        if len(self.pairs) >= MAX_DIRECT_PAIRS:
            return None
        slot = self.next_slot if self.next_slot > current else current + DIRECT_LEAD_SLOTS
        self.pairs[slot] = (pcm, None)
        self.next_slot = slot + 1
        return slot

    async def run(self, http, url, track, resampler):
        render_queue = asyncio.Queue(maxsize=2)

        def enqueue(pcm):
            slot = self.publish_audio(pcm)
            if slot is None:
                return
            if render_queue.full():
                render_queue.get_nowait()
                self.dropped += 1
            render_queue.put_nowait((pcm, None, False, slot))

        async def capture():
            clock = asyncio.get_running_loop()
            pending = bytearray()
            deadline = clock.time() + INPUT_GAP_SECONDS
            while True:
                try:
                    async with asyncio.timeout_at(deadline):
                        source = await track.recv()
                except TimeoutError:
                    # 上行暂时无音频也继续驱动原头像，收到 PCM 后恢复直驱。
                    enqueue(bytes(pending).ljust(2 * PCM_CHUNK, b"\0"))
                    pending.clear()
                    self.idle_input_pairs += 1
                    self.live_input_pairs = 0
                    deadline = max(deadline + PAIR_SECONDS, clock.time() + PAIR_SECONDS / 2)
                    continue
                deadline = clock.time() + INPUT_GAP_SECONDS
                for frame in resampler.resample(source):
                    pending.extend(bytes(frame.planes[0])[:frame.samples * 2])
                    while len(pending) >= 2 * PCM_CHUNK:
                        pcm = bytes(pending[:2 * PCM_CHUNK])
                        del pending[:2 * PCM_CHUNK]
                        enqueue(pcm)
                        self.live_input_pairs += 1

        async def render_input():
            while True:
                yield await render_queue.get()

        async def render():
            while True:
                try:
                    await self.exchange(http, url, render_input())
                except Exception as error:
                    LOG.warning("Direct Renderer interrupted, reconnecting: %s", error)
                self.state = "recovering"
                await asyncio.sleep(0.5)

        # 音频按输入时钟播放。推理跟不上时只舍弃过时的画面，保留原声。
        task = asyncio.create_task(render())
        try:
            await capture()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def accept(self, pcm, picture, reply, ending, slot):
        self.received += 1
        if slot in self.pairs:
            self.pairs[slot] = (pcm, picture)
        else:
            self.dropped += 1

    async def exchange(self, http, url, audio):
        pending = asyncio.Queue(maxsize=self.pending_limit)
        decoder = CodecContext.create("mjpeg", "r")
        decoder.thread_count = 1
        async with asyncio.timeout(5):
            ws = await http.ws_connect(url, heartbeat=15, max_msg_size=MAX_MESSAGE,
                                       timeout=ClientWSTimeout(ws_close=2))
        async with ws:
            self.state = "streaming"

            async def send():
                async for pcm, reply, ending, slot in audio:
                    async with asyncio.timeout(2):
                        await pending.put((pcm, reply, ending, slot))
                    await ws.send_bytes(pcm[:PCM_CHUNK])
                    await ws.send_bytes(pcm[PCM_CHUNK:])

            async def receive():
                index = 0
                while True:
                    message = await ws.receive()
                    if message.type != WSMsgType.BINARY:
                        raise ValueError("Renderer stream closed or invalid message")
                    if pending.empty():
                        raise ValueError("Renderer returned a pair without matching input")
                    pcm, reply, ending, slot = pending.get_nowait()
                    sequence = PAIR_HEADER.pack(index)
                    prefix = sequence + pcm
                    if not message.data.startswith(prefix) or len(message.data) == len(prefix):
                        raise ValueError("Renderer audio or sequence mismatch")
                    pictures = await asyncio.to_thread(decoder.decode, Packet(message.data[len(prefix):]))
                    if len(pictures) != 1:
                        raise ValueError("Renderer must return one video frame per audio pair")
                    await self.accept(pcm, pictures[0], reply, ending, slot)
                    index += 1

            tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in tasks:
                    if task in done:
                        task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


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
            while len(pending) >= 2 * PCM_CHUNK:
                await self.pcm.put(bytes(pending[:2 * PCM_CHUNK]))
                del pending[:2 * PCM_CHUNK]
        if pending:
            await self.pcm.put(bytes(pending).ljust(2 * PCM_CHUNK, b"\0"))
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
        silence = bytes(2 * PCM_CHUNK)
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
                samples = memoryview(pcm[half * PCM_CHUNK:(half + 1) * PCM_CHUNK]).cast("h")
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
    resampler = AudioResampler(format="s16", layout="mono", rate=RATE)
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
