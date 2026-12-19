"""原声直驱的 Renderer 协议与共享播放时钟。"""

import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass, field

from aiohttp import ClientWSTimeout, WSMsgType
from av import CodecContext, Packet, VideoFrame
from yarl import URL

from .protocol import (
    MAX_MESSAGE_BYTES,
    MAX_PLAYOUT_PAIRS,
    PAIR_FPS,
    PAIR_HEADER,
    PAIR_SECONDS,
    PCM_CHUNK_BYTES,
    VIDEO_CATCHUP_SLOTS,
)

LOG = logging.getLogger(__name__)
# 渲染窗口需要 6 个时隙，另留 2 个时隙让输入和推理并行。
DIRECT_PENDING = 8
# 预留浏览器上行抖动及本机编码竞争的余量，音频和口型共用此延迟。
DIRECT_LEAD_SLOTS = 14
MAX_DIRECT_PAIRS = MAX_PLAYOUT_PAIRS + DIRECT_LEAD_SLOTS
INPUT_GAP_SECONDS = 0.16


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
    lead_slots: int = DIRECT_LEAD_SLOTS
    raw_frames: bool = False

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
        slot = self.next_slot if self.next_slot > current else current + self.lead_slots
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
                    enqueue(bytes(pending).ljust(2 * PCM_CHUNK_BYTES, b"\0"))
                    pending.clear()
                    self.idle_input_pairs += 1
                    self.live_input_pairs = 0
                    deadline = max(deadline + PAIR_SECONDS, clock.time() + PAIR_SECONDS / 2)
                    continue
                deadline = clock.time() + INPUT_GAP_SECONDS
                for frame in resampler.resample(source):
                    pending.extend(bytes(frame.planes[0])[:frame.samples * 2])
                    while len(pending) >= 2 * PCM_CHUNK_BYTES:
                        pcm = bytes(pending[:2 * PCM_CHUNK_BYTES])
                        del pending[:2 * PCM_CHUNK_BYTES]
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
        if self.raw_frames:
            url = URL(url).update_query(raw="1")
        pending = asyncio.Queue(maxsize=self.pending_limit)
        decoder = CodecContext.create("mjpeg", "r")
        decoder.thread_count = 1
        async with asyncio.timeout(5):
            ws = await http.ws_connect(url, heartbeat=15, max_msg_size=MAX_MESSAGE_BYTES,
                                       timeout=ClientWSTimeout(ws_close=2))
        async with ws:
            self.state = "streaming"

            async def send():
                async for pcm, reply, ending, slot in audio:
                    async with asyncio.timeout(2):
                        await pending.put((pcm, reply, ending, slot))
                    await ws.send_bytes(pcm[:PCM_CHUNK_BYTES])
                    await ws.send_bytes(pcm[PCM_CHUNK_BYTES:])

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
                    payload = message.data[len(prefix):]
                    if self.raw_frames and payload.startswith(b"YUV1"):
                        picture = unpack_low_latency_frame(payload[4:])
                    else:
                        pictures = await asyncio.to_thread(decoder.decode, Packet(payload))
                        if len(pictures) != 1:
                            raise ValueError("Renderer must return one video frame per audio pair")
                        picture = pictures[0]
                    await self.accept(pcm, picture, reply, ending, slot)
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


def unpack_low_latency_frame(payload):
    width, height = 360, 640
    if len(payload) != width * height * 3 // 2:
        raise ValueError("Invalid raw Renderer frame")
    frame = VideoFrame(width, height, "yuv420p")
    offset = 0
    for plane in frame.planes:
        row_bytes = plane.width
        size = row_bytes * plane.height
        source = payload[offset:offset + size]
        if plane.line_size != row_bytes:
            padded = bytearray(plane.buffer_size)
            for row in range(plane.height):
                padded[row * plane.line_size:row * plane.line_size + row_bytes] = source[row * row_bytes:(row + 1) * row_bytes]
            source = padded
        plane.update(source)
        offset += size
    return frame
