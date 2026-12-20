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
    MAX_PLAYOUT_PAIRS,
    PAIR_FPS,
    PAIR_SECONDS,
    PCM_CHUNK_BYTES,
    SAMPLE_RATE,
)

# 对话回复最多8组渲染请求在途中，首轮预留8个40ms时隙，后续回复正常预留4个
MAX_PENDING = 8
PLAYOUT_LEAD_SLOTS = 4
FIRST_REPLY_LEAD_SLOTS = 8
REPLY_PLAYOUT_PAIRS = MAX_PLAYOUT_PAIRS + FIRST_REPLY_LEAD_SLOTS - PLAYOUT_LEAD_SLOTS


@dataclass
# 每一轮数字人回复独立持有 PCM 队列、最终渲染 Event、配对计数与音频末尾的时隙
class RenderedReply:
    trace: object
    # default_factory 为每个回复创建独立的4项队列和 Event，而不是让多个轮次共享可变对象
    pcm: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4))
    rendered: asyncio.Event = field(default_factory=asyncio.Event)
    input_ended: bool = False
    failed: bool = False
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

    pending_limit = MAX_PENDING

    reply: RenderedReply | None = None
    tail: int | None = None
    first_reply_started: bool = False

    # 异步生成器按40ms节拍提供一组 PCM，没回复可播时用全零静音维持头像渲染
    async def audio(self):
        clock = asyncio.get_running_loop()
        deadline = clock.time()
        silence = bytes(2 * PCM_CHUNK_BYTES)
        while True:
            await asyncio.sleep(max(0, deadline - clock.time()))
            # 依据单调时钟安排下一次发送，已有回复也不能无限快速向 Renderer 推送
            deadline = max(deadline + PAIR_SECONDS, clock.time() + PAIR_SECONDS / 2)
            reply = self.reply
            # 当前回复有数据时取下一组，否则继续发送与回复无关的静音
            if reply is not None and not reply.input_ended and not reply.pcm.empty():
                pcm = reply.pcm.get_nowait()
                if pcm is not None:
                    yield pcm, reply, False, None
                    continue
                # 读到本轮 None 后发送一次带 ending=True 的静音作为结束标记，后续空闲组不再关联这轮
                reply.input_ended = True
                yield silence, reply, True, None
                continue
            yield silence, None, False, None

    # 只停止与当前 reply 对象相同的轮次，删除缓存中属于它的配对，避免误清新轮
    def stop_reply(self, reply):
        if reply is not None and self.reply is reply:
            self.reply = None
            for slot in [slot for slot, pair in self.pairs.items() if pair[2] is reply]:
                del self.pairs[slot]

    # Renderer 返回配对时按当前时钟重新规划未来播放时隙，不播放已被打断轮次的过期音画
    async def accept(self, pcm, picture, reply, ending, _slot):
        clock = asyncio.get_running_loop()
        if self.origin is None:
            self.origin = clock.time()
        # starts_reply 区分本轮首组与普通后续配对，首句预留更多启动缓冲
        starts_reply = reply is not None and not ending and reply.tail is None
        lead = PLAYOUT_LEAD_SLOTS if self.first_reply_started else FIRST_REPLY_LEAD_SLOTS
        while reply is None or self.reply is reply:
            current = int((clock.time() - self.origin) * PAIR_FPS)
            # 冷启动后即使待机已经耗掉余量，首句也要先留出足够的口型帧缓冲。
            # 根据当前时隙和尾部已计划位置选择新的单调时隙；落后时至少跳到未来位置
            earliest = current + (lead if self.tail is None or starts_reply else 1)
            slot = earliest if self.tail is None else max(self.tail + 1, earliest)
            # 持续清理过期配对，若未来缓冲太长或队列满则等待播放消费后再放入
            while self.pairs and next(iter(self.pairs)) < current - 3:
                self.pairs.popitem(last=False)
            if slot <= current + FIRST_REPLY_LEAD_SLOTS + 1 and len(self.pairs) < REPLY_PLAYOUT_PAIRS:
                break
            await asyncio.sleep(0.02)
        # while 的 else 在循环自然结束时执行；此处表示该 reply 已被替换
        else:
            return
        self.tail = slot
        # 结束标记对应 Renderer 已返回全部本轮配对，设置 Event 让 play_to_end 继续
        if ending:
            reply.trace.mark("render.end", frames=reply.frames)
            reply.rendered.set()
            reply = None
        # 首组渲染完成即标记 media.start/playing，实际发送首个音频/视频帧另记
        if starts_reply:
            self.first_reply_started = True
            reply.trace.mark("render.first_frame")
            reply.trace.mark("media.start")
            reply.trace.status = "playing"
        # 逐半组20ms检查 PCM 峰值振幅，记录本次回复首次有声所在配对和半组位置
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
        # 缓存元组固定为 PCM、画面和所属 reply，媒体轨可以识别它属于哪轮
        self.pairs[slot] = (pcm, picture, reply)
        self.received += 1

    # 先等待渲染完成通知，再等最后一个本轮配对的计划播放时间（含视频发送补偿）
    async def play_to_end(self, reply):
        await reply.rendered.wait()
        if reply.failed or reply.tail is None:
            # 说明：Renderer 没有返回任何回复帧
            raise ValueError("Renderer returned no reply frames")
        end = self.origin + (reply.tail + 1) * PAIR_SECONDS + self.video_delay
        await asyncio.sleep(max(0, end - asyncio.get_running_loop().time()))
        if reply.failed:
            # 说明：播放过程中 Renderer 连接断开
            raise ValueError("Renderer disconnected during playback")


# 将 TTS 分块或完整音频转换为 Renderer 的16kHz mono s16 PCM，并以异步生成器逐块交付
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
