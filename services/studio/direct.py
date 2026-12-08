"""原声直驱的 Renderer 协议与共享播放时钟。"""

import asyncio
import struct
from collections import OrderedDict
from dataclasses import dataclass, field

from aiohttp import ClientWSTimeout, WSMsgType
from av import AudioFrame, AudioResampler, CodecContext, Packet

RATE = 16000
PCM_CHUNK = RATE // 50 * 2
PAIR_HEADER = struct.Struct("!I")
MAX_PENDING = 8
MAX_PLAYOUT_PAIRS = 10
MAX_MESSAGE = 1024 * 1024
VIDEO_CATCHUP_SLOTS = 1
PLAYOUT_LEAD_SLOTS = 4


@dataclass
class DirectStream:
    origin: float | None = None
    first_slot: int | None = None
    pairs: OrderedDict = field(default_factory=OrderedDict)
    received: int = 0
    dropped: int = 0
    held_video_frames: int = 0
    state: str = "waiting"
    video_delay: float = 0

    def publish(self, pcm, picture):
        now = asyncio.get_running_loop().time()
        if self.origin is None:
            self.origin = now
        current = int((now - self.origin) * 25)
        if self.first_slot is None:
            self.first_slot = current + PLAYOUT_LEAD_SLOTS
        slot = self.first_slot + self.received
        self.received += 1
        if slot <= current:
            self.dropped += 1
            self.first_slot = current + PLAYOUT_LEAD_SLOTS - self.received
            return
        retain_slots = 1 + VIDEO_CATCHUP_SLOTS + int(self.video_delay * 25)
        while self.pairs and next(iter(self.pairs)) < current - retain_slots:
            self.pairs.popitem(last=False)
        if len(self.pairs) >= MAX_PLAYOUT_PAIRS:
            oldest = next(iter(self.pairs))
            if oldest >= current:
                self.dropped += 1
                return
            self.pairs.popitem(last=False)
        self.pairs[slot] = (pcm, picture)

    async def run(self, http, url, track, resampler):
        async def microphone():
            while True:
                for frame in resampler.resample(await track.recv()):
                    yield bytes(frame.planes[0])[:frame.samples * 2]

        await self.exchange(http, url, microphone())

    async def accept(self, pcm, picture):
        self.publish(pcm, picture)

    async def exchange(self, http, url, audio, *, finish=False):
        pending = asyncio.Queue(maxsize=MAX_PENDING)
        decoder = CodecContext.create("mjpeg", "r")
        async with asyncio.timeout(5):
            ws = await http.ws_connect(url, heartbeat=15, max_msg_size=MAX_MESSAGE,
                                       timeout=ClientWSTimeout(ws_close=2))
        async with ws:
            self.state = "streaming"

            async def send():
                pcm = bytearray()
                first = None
                async for data in audio:
                    pcm.extend(data)
                    while len(pcm) >= PCM_CHUNK:
                        chunk = bytes(pcm[:PCM_CHUNK])
                        del pcm[:PCM_CHUNK]
                        if first is None:
                            first = chunk
                        else:
                            async with asyncio.timeout(2):
                                await pending.put(first + chunk)
                            first = None
                        await ws.send_bytes(chunk)
                if finish:
                    if first is not None or pcm:
                        last = (first or b"") + pcm
                        pair = bytes(last).ljust(2 * PCM_CHUNK, b"\0")
                        async with asyncio.timeout(2):
                            await pending.put(pair)
                        if first is None:
                            await ws.send_bytes(pair[:PCM_CHUNK])
                        await ws.send_bytes(pair[PCM_CHUNK:])
                    await ws.send_str("end")

            async def receive():
                index = 0
                while True:
                    message = await ws.receive()
                    if finish and message.type == WSMsgType.TEXT and message.data == "done" and pending.empty():
                        return
                    if message.type != WSMsgType.BINARY:
                        raise ValueError("Renderer stream closed or invalid message")
                    if pending.empty():
                        raise ValueError("Renderer returned a pair without matching input")
                    pcm = pending.get_nowait()
                    sequence = PAIR_HEADER.pack(index)
                    prefix = sequence + pcm
                    if not message.data.startswith(prefix) or len(message.data) == len(prefix):
                        raise ValueError("Renderer audio or sequence mismatch")
                    pictures = decoder.decode(Packet(message.data[len(prefix):]))
                    if len(pictures) != 1:
                        raise ValueError("Renderer must return one video frame per audio pair")
                    await self.accept(pcm, pictures[0])
                    index += 1

            if finish:
                async with asyncio.TaskGroup() as group:
                    group.create_task(send())
                    group.create_task(receive())
                return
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
class ReplyStream(DirectStream):
    """对话不能跳过合成音频。来得太快时背压，晚到时从下一组时隙恢复。"""

    trace: object = None
    tail: int | None = None
    voiced_slot: int | None = None
    voiced_half: int = 0

    async def accept(self, pcm, picture):
        clock = asyncio.get_running_loop()
        if self.origin is None:
            self.origin = clock.time()
        while True:
            current = int((clock.time() - self.origin) * 25)
            if self.tail is None:
                slot = current + PLAYOUT_LEAD_SLOTS
            else:
                slot = max(self.tail + 1, current + 1)
            while self.pairs and next(iter(self.pairs)) < current - 3:
                self.pairs.popitem(last=False)
            if slot <= current + PLAYOUT_LEAD_SLOTS + 1 and len(self.pairs) < MAX_PLAYOUT_PAIRS:
                break
            await asyncio.sleep(0.02)
        if self.tail is None:
            self.trace.mark("render.first_frame")
            self.trace.mark("media.start")
            self.trace.status = "playing"
        self.tail = slot
        if self.voiced_slot is None:
            for half in range(2):
                samples = memoryview(pcm[half * PCM_CHUNK:(half + 1) * PCM_CHUNK]).cast("h")
                if max(map(abs, samples)) > 230:
                    self.voiced_slot = slot
                    self.voiced_half = half
                    break
        self.pairs[slot] = (pcm, picture)
        self.received += 1

    async def play_to_end(self):
        if self.tail is None:
            raise ValueError("Renderer returned no reply frames")
        end = self.origin + (self.tail + 1) / 25 + self.video_delay
        await asyncio.sleep(max(0, end - asyncio.get_running_loop().time()))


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
