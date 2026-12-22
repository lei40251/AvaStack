"""合成语音的重采样、音画配对与回复播放。

功能：把合成语音重采样、与口型画面配对，并调度回复播放。
上游：session/conversation.py、session/session.py。
下游：renderer/direct_stream.py、renderer/protocol.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
from dataclasses import dataclass, field  # 标准库 dataclasses：数据类

from av import AudioFrame, AudioResampler  # 第三方 PyAV：FFmpeg 音视频编解码

from .direct_stream import DirectStream  # 项目内：直驱渲染流 DirectStream
from .protocol import (  # 项目内：渲染协议常量
    PAIR_FPS,
    PAIR_SECONDS,
    PCM_CHUNK_BYTES,
    SAMPLE_RATE,
)


@dataclass
class RenderedReply:
    trace: object
    # default_factory 为每个回复创建独立的4项队列和 Event，而不是让多个轮次共享可变对象
    pcm: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4))
    scheduled: asyncio.Event = field(default_factory=asyncio.Event)
    input_ended: bool = False
    frames: int = 0
    # tail 是本轮最后一个有声/非结束配对时隙；voiced_slot 和 voiced_half 定位首个超过振幅阈值的半块音频
    tail: int | None = None
    voiced_slot: int | None = None
    voiced_half: int = 0

    # 消费重采样的异步生成器，累积字节并切成每组40ms PCM
    async def enqueue(self, audio):
        pending = bytearray()
        async for chunk in audio:
            pending.extend(chunk)
            while len(pending) >= 2 * PCM_CHUNK_BYTES:
                # 有界队列满时 await 暂停生产者，防止 TTS 比播放器快时积压整段音频
                await self.pcm.put(bytes(pending[:2 * PCM_CHUNK_BYTES]))
                del pending[:2 * PCM_CHUNK_BYTES]
        # 结束时为不足40ms的最后一组补静音，再用 None 标记该轮 PCM 完结
        if pending:
            await self.pcm.put(bytes(pending).ljust(2 * PCM_CHUNK_BYTES, b"\0"))
        await self.pcm.put(None)


@dataclass
# ReplyStream 继承 DirectStream 的双向 WS 协议；待机和多个回复共享时间轴及同一连接
class ReplyStream(DirectStream):
    """保持待机画面和回复使用同一个 Renderer 会话与播放时钟。"""

    reply: RenderedReply | None = None
    # 只保留最新的待渲染请求。已排好的 PCM 不受 WebSocket 背压影响。
    render_queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))

    async def schedule_audio(self):
        clock = asyncio.get_running_loop()
        if self.origin is None:
            self.origin = clock.time()
        silence = bytes(2 * PCM_CHUNK_BYTES)
        tick = int((clock.time() - self.origin) * PAIR_FPS)
        while True:
            await asyncio.sleep(max(0, self.origin + tick * PAIR_SECONDS - clock.time()))
            current = int((clock.time() - self.origin) * PAIR_FPS)
            # 短暂调度抖动由预缓冲吸收，长时间挂起后从当前时间恢复。
            tick = max(tick, current - self.lead_slots + 1)
            slot = tick + self.lead_slots
            # 保留 160ms 历史，覆盖视频发送补偿和调度抖动。
            while self.pairs and next(iter(self.pairs)) < current - 4:
                self.pairs.popitem(last=False)
            reply = self.reply
            pcm = silence
            if reply is None or reply.input_ended or reply.pcm.empty():
                reply = None
            else:
                data = reply.pcm.get_nowait()
                if data is None:
                    reply.input_ended = True
                    reply.scheduled.set()
                    reply = None
                else:
                    pcm = data
                    if reply.tail is None:
                        reply.trace.mark("media.start")
                        reply.trace.status = "playing"
                    reply.tail = slot
                    if reply.voiced_slot is None:
                        for half in range(2):
                            samples = memoryview(pcm)[half * PCM_CHUNK_BYTES:(half + 1) * PCM_CHUNK_BYTES].cast("h")
                            if max(map(abs, samples)) > 230:
                                reply.voiced_slot, reply.voiced_half = slot, half
                                break
            self.pairs[slot] = (pcm, None, reply)
            if self.render_queue.full():
                self.render_queue.get_nowait()
                self.dropped += 1
            self.render_queue.put_nowait((pcm, reply, False, slot))
            tick += 1

    async def render_input(self):
        while True:
            item = await self.render_queue.get()
            if item[3] in self.pairs:
                yield item

    def stop_reply(self, reply):
        if reply is not None and self.reply is reply:
            self.reply = None
            for slot in [slot for slot, pair in self.pairs.items() if pair[2] is reply]:
                del self.pairs[slot]

    async def accept(self, pcm, picture, reply, ending, slot):
        # 画面只填回原时隙，绝不把迟到的口型挪到后面的语音上。
        self.received += 1
        pair = self.pairs.get(slot)
        deadline = self.origin + (slot + 1) * PAIR_SECONDS + self.video_delay
        if pair is None or pair[2] is not reply or asyncio.get_running_loop().time() >= deadline:
            self.dropped += 1
            return
        self.pairs[slot] = (pair[0], picture, reply)
        if reply is not None:
            if not reply.frames:
                reply.trace.mark("render.first_frame")
            reply.frames += 1

    async def play_to_end(self, reply):
        await reply.scheduled.wait()
        if reply.tail is None:
            raise ValueError("TTS returned no audio")
        end = self.origin + (reply.tail + 1) * PAIR_SECONDS + self.video_delay
        await asyncio.sleep(max(0, end - asyncio.get_running_loop().time()))
        reply.trace.mark("render.end", frames=reply.frames)


async def resample_reply(queue, rate):
    resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    remainder = b""
    # 网络分块可能切在16位样本中间，拼上旧 remainder 后只处理完整的2字节样本
    while (chunk := await queue.get()) is not None:
        data = remainder + chunk
        size = len(data) // 2 * 2
        remainder = data[size:]
        if size:
            frame = AudioFrame(format="s16", layout="mono", samples=size // 2)
            frame.sample_rate = rate
            plane = frame.planes[0]
            plane.update(data[:size].ljust(plane.buffer_size, b"\0"))
            # PyAV 重采样可能生成多个音频帧；切片仅取有效样本而非对齐后的整块缓冲
            for output in resampler.resample(frame):
                yield bytes(output.planes[0])[:output.samples * 2]
    # 队列读到 None 后用 resample(None) 刷新重采样器内部尾部样本
    for output in resampler.resample(None):
        yield bytes(output.planes[0])[:output.samples * 2]
