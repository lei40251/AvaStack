"""原声直驱的 Renderer 协议与共享播放时钟。

功能：原声直驱的 Renderer WebSocket 协议与共享播放时钟。
上游：session/session.py、renderer/reply_stream.py。
下游：renderer/protocol.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import logging  # 标准库 logging：日志记录
from collections import OrderedDict  # 标准库 collections：容器类型
from dataclasses import dataclass, field  # 标准库 dataclasses：数据类

from aiohttp import ClientWSTimeout, WSMsgType  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from av import CodecContext, Packet, VideoFrame  # 第三方 PyAV：FFmpeg 音视频编解码
from yarl import URL  # 第三方 yarl：URL 解析与拼接

from .protocol import (  # 项目内：渲染协议常量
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
# 14个前置时隙 ×40ms = 560ms，MAX_DIRECT_PAIRS 还包含可保留的历史/未来画面余量
MAX_DIRECT_PAIRS = MAX_PLAYOUT_PAIRS + DIRECT_LEAD_SLOTS
INPUT_GAP_SECONDS = 0.16


# 每个 DirectStream 拥有独立播放时钟、配对缓存和计数；ReplyStream 继承共同的 WebSocket 交换逻辑
@dataclass
class DirectStream:
    pending_limit = DIRECT_PENDING

    # origin 为时隙0的单调时间；next_slot 为下一组输入预计使用的逻辑序号
    origin: float | None = None
    next_slot: int = 0
    # OrderedDict 保持时隙插入顺序，default_factory 确保每个会话有自己的缓存对象
    pairs: OrderedDict = field(default_factory=OrderedDict)
    # received 统计返回配对，dropped 统计输入队列丢弃或过期返回，held 表示重复发送上次画面
    received: int = 0
    dropped: int = 0
    held_video_frames: int = 0
    longest_video_hold: int = 0
    late_video_frames: int = 0
    idle_input_pairs: int = 0
    live_input_pairs: int = 0
    state: str = "waiting"
    # video_delay 仅补偿视频实际发送时刻；lead_slots 为音画统一缓冲量，raw_frames 选择原始YUV格式
    video_delay: float = 0
    lead_slots: int = DIRECT_LEAD_SLOTS
    raw_frames: bool = False

    # 输入音频在等待 Renderer 之前立即安排播放时隙，独立于推理完成速度
    def publish_audio(self, pcm):
        now = asyncio.get_running_loop().time()
        if self.origin is None:
            self.origin = now
        # elapsed ×25fps 换算当前配对时隙；retain_slots 保留视频可能仍需使用的少量历史帧
        current = int((now - self.origin) * PAIR_FPS)
        retain_slots = 1 + VIDEO_CATCHUP_SLOTS + int(self.video_delay * PAIR_FPS)
        # next(iter(dict)) 获取最早插入的键；逐个移除已过期的配对，限制内存
        while self.pairs and next(iter(self.pairs)) < current - retain_slots:
            self.pairs.popitem(last=False)
        # 缓存容量不足时无法新安排时隙，None 通知调用方本次不进入渲染队列
        if len(self.pairs) >= MAX_DIRECT_PAIRS:
            return None
        # 下一时隙若在未来则连续安排，否则重新以当前时隙+缓冲余量开始；画面尚未返回时为 None
        slot = self.next_slot if self.next_slot > current else current + self.lead_slots
        self.pairs[slot] = (pcm, None)
        self.next_slot = slot + 1
        return slot

    # 采集与渲染各自并行；2项待推理队列优先保留最新的音频请求
    async def run(self, http, url, track, resampler):
        render_queue = asyncio.Queue(maxsize=2)

        # 闭包先保存本组原声，再尝试交给 Renderer，避免画面推理慢拖住音频采集
        def enqueue(pcm):
            slot = self.publish_audio(pcm)
            if slot is None:
                return
            # 队列满时丢最旧的未发送画面请求，PCM 已在播放配对中仍可下行
            if render_queue.full():
                render_queue.get_nowait()
                self.dropped += 1
            render_queue.put_nowait((pcm, None, False, slot))

        # 持续读取用户音轨，用超时处理麦克风断续、静音抑制或网络缺口
        async def capture():
            clock = asyncio.get_running_loop()
            pending = bytearray()
            deadline = clock.time() + INPUT_GAP_SECONDS
            while True:
                try:
                    # timeout_at 使用绝对单调时间；超时后用静音或已有部分音频凑成一组40msPCM
                    async with asyncio.timeout_at(deadline):
                        source = await track.recv()
                except TimeoutError:
                    # 上行暂时无音频也继续驱动原头像，收到 PCM 后恢复直驱。
                    enqueue(bytes(pending).ljust(2 * PCM_CHUNK_BYTES, b"\0"))
                    pending.clear()
                    # 连续真实输入计数重置并用 idle 计数跟踪暂时无输入的情况
                    self.idle_input_pairs += 1
                    self.live_input_pairs = 0
                    deadline = max(deadline + PAIR_SECONDS, clock.time() + PAIR_SECONDS / 2)
                    continue
                # 收到新帧时重新设置160ms的输入缺口截止时间
                deadline = clock.time() + INPUT_GAP_SECONDS
                for frame in resampler.resample(source):
                    pending.extend(bytes(frame.planes[0])[:frame.samples * 2])
                    # 累计每两块20ms音频为一组，转成不可变 bytes 后送入播放与渲染队列
                    while len(pending) >= 2 * PCM_CHUNK_BYTES:
                        pcm = bytes(pending[:2 * PCM_CHUNK_BYTES])
                        del pending[:2 * PCM_CHUNK_BYTES]
                        enqueue(pcm)
                        self.live_input_pairs += 1

        # 异步生成器不断 yield 队列数据，exchange 的发送协程按需取走
        async def render_input():
            while True:
                yield await render_queue.get()

        # Renderer 通信是可恢复的后台任务；连接异常后短暂等待，再用同一媒体时钟重建 WebSocket
        async def render():
            while True:
                try:
                    await self.exchange(http, url, render_input())
                except Exception as error:
                    # 说明：直驱 Renderer 中断，正在重连（%s 为错误对象）
                    LOG.warning("Direct Renderer interrupted, reconnecting: %s", error)
                self.state = "recovering"
                await asyncio.sleep(0.5)

        # 音频按输入时钟播放。推理跟不上时只舍弃过时的画面，保留原声。
        # 采集协程是主生命周期；主任务停止的 finally 必须取消并等待独立渲染协程
        task = asyncio.create_task(render())
        try:
            await capture()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # 配对返回时填充原播放时隙的画面；如果对应键已过期则统计迟到丢弃
    async def accept(self, pcm, picture, reply, ending, slot):
        self.received += 1
        if slot in self.pairs:
            self.pairs[slot] = (pcm, picture)
        else:
            self.dropped += 1

    # 与 Renderer 的通用 WebSocket 双向通信，原声直驱及对话回复共享这段逻辑
    async def exchange(self, http, url, audio):
        # 低延迟请求通过 raw=1 告诉服务器返回未压缩 YUV，否则使用 JPEG
        if self.raw_frames:
            url = URL(url).update_query(raw="1")
        # pending 保存已发送、尚未返回的每组输入及其所属回复；有界队列限制未完成推理数量
        pending = asyncio.Queue(maxsize=self.pending_limit)
        decoder = CodecContext.create("mjpeg", "r")
        decoder.thread_count = 1
        # WebSocket 建立限制5秒，心跳15秒，关闭握手另有2秒超时
        async with asyncio.timeout(5):
            ws = await http.ws_connect(url, heartbeat=15, max_msg_size=MAX_MESSAGE_BYTES,
                                       timeout=ClientWSTimeout(ws_close=2))
        async with ws:
            self.state = "streaming"

            # 发送协程逐组消费 PCM 与上下文；先登记在途记录，再拆成两条20ms二进制消息
            async def send():
                async for pcm, reply, ending, slot in audio:
                    # 若在途队列两秒仍无位置，视为渲染背压异常，交由外层断线恢复
                    async with asyncio.timeout(2):
                        await pending.put((pcm, reply, ending, slot))
                    await ws.send_bytes(pcm[:PCM_CHUNK_BYTES])
                    await ws.send_bytes(pcm[PCM_CHUNK_BYTES:])

            # 接收协程独立等待 Renderer 消息，index 是该条 WebSocket 的返回序号
            async def receive():
                index = 0
                while True:
                    message = await ws.receive()
                    if message.type != WSMsgType.BINARY:
                        # 说明：Renderer 流已关闭或收到无效消息
                        raise ValueError("Renderer stream closed or invalid message")
                    # 协议要求每个响应对应一个已发送请求，否则无法安全匹配音画
                    if pending.empty():
                        raise ValueError("Renderer returned a pair without matching input")
                    # 取出最早等待的记录，验证4字节序号和原始 PCM 都完全一致
                    pcm, reply, ending, slot = pending.get_nowait()
                    sequence = PAIR_HEADER.pack(index)
                    prefix = sequence + pcm
                    if not message.data.startswith(prefix) or len(message.data) == len(prefix):
                        # 说明：Renderer 返回的音频数据或序号不匹配
                        raise ValueError("Renderer audio or sequence mismatch")
                    # 去掉序号和 PCM 前缀后才是图片载荷；YUV1 标识低延迟原始帧
                    payload = message.data[len(prefix):]
                    if self.raw_frames and payload.startswith(b"YUV1"):
                        picture = unpack_low_latency_frame(payload[4:])
                    else:
                        # JPEG 解码是同步 CPU 操作，交给线程防止事件循环阻塞；协议要求一组只对应一帧画面
                        pictures = await asyncio.to_thread(decoder.decode, Packet(payload))
                        if len(pictures) != 1:
                            # 说明：每对音频必须对应返回一帧视频画面
                            raise ValueError("Renderer must return one video frame per audio pair")
                        picture = pictures[0]
                    # 由具体流的 accept 决定填入旧时隙还是重新安排回复播放时间
                    await self.accept(pcm, picture, reply, ending, slot)
                    index += 1

            # 并行发送与接收；任意一侧结束时取 result 传播异常，并在 finally 取消另一侧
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


# 将约定的360×640原始 YUV420p 字节还原为 PyAV VideoFrame
def unpack_low_latency_frame(payload):
    width, height = 360, 640
    # YUV420p 由全分辨率 Y 和各四分之一面积的 U、V 组成，总字节数为宽×高×1.5
    if len(payload) != width * height * 3 // 2:
        raise ValueError("Invalid raw Renderer frame")
    frame = VideoFrame(width, height, "yuv420p")
    offset = 0
    for plane in frame.planes:
        row_bytes = plane.width
        size = row_bytes * plane.height
        source = payload[offset:offset + size]
        # PyAV 每行可能因内存对齐比有效像素更宽，需要逐行复制到带填充的平面缓冲区
        if plane.line_size != row_bytes:
            padded = bytearray(plane.buffer_size)
            for row in range(plane.height):
                padded[row * plane.line_size:row * plane.line_size + row_bytes] = source[row * row_bytes:(row + 1) * row_bytes]
            source = padded
        plane.update(source)
        offset += size
    return frame
