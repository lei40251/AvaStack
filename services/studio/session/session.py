"""单连接的初始化、任务持有与关闭。"""

import asyncio
import logging
import os
import time
import uuid
from collections import deque
from pathlib import Path

from yarl import URL

from ..media.connection import MediaConnection
from ..media.echo import PlaybackEcho
from ..renderer.direct_stream import DirectStream
from ..renderer.reply_stream import ReplyStream
from .audio_input import AudioInput
from .conversation import Conversation
from .turn import INPUT_LIMIT, Turn

LOG = logging.getLogger(__name__)
DEMO_DIRECT_VIDEO_OFFSET_MS = 40
# 自动开轮的能量门槛和持续有声时长
VAD_RMS = 350
VAD_START_MS = 60


class Session:
    """每条媒体连接独立持有输入、对话轮次和播放缓冲。"""

    def __init__(
        self, connection: MediaConnection, providers, settings, *, auto=False, direct=False, video=True
    ):
        self.id = uuid.uuid4().hex
        self.connection = connection
        self.video_enabled = video
        self.providers = providers
        self.settings = settings
        self.direct_stream = None
        low_latency = os.getenv("STUDIO_LOW_LATENCY_RENDER") == "1"
        if low_latency:
            avatar_id = URL(settings.direct_render_url).query.get("avatar", "")
            crops = Path("/avatars") / avatar_id / "face_imgs"
            low_latency = bool(avatar_id and crops.is_dir() and
                               sum(path.suffix.lower() in (".jpg", ".jpeg", ".png")
                                   for path in crops.iterdir()) == 1)
        if direct:
            delay_ms = settings.direct_video_delay_ms
            if settings.demo_mode_picker:
                delay_ms += DEMO_DIRECT_VIDEO_OFFSET_MS
            self.direct_stream = (DirectStream(video_delay=0, lead_slots=9, raw_frames=True)
                                  if low_latency else DirectStream(video_delay=delay_ms / 1000))
        self.reply_stream = (
            ReplyStream(video_delay=0 if low_latency else settings.direct_video_delay_ms / 1000,
                        raw_frames=low_latency)
            if video
            and not direct
            and getattr(settings, "render_reply_streaming", False)
            and settings.direct_render_url
            else None
        )
        self.auto_mode = auto and not direct
        self.streaming_asr = self.auto_mode and settings.asr_session_streaming
        self.echo = PlaybackEcho() if self.streaming_asr else None
        self.audio_input = AudioInput(self.streaming_asr)
        self.asr_task = None
        self.render_task = None
        self.asr_segment = -1
        self.asr_turn = None
        self.playback = None
        self.idle_video = None
        self.current_turn = None
        self.audio_capture_task = None
        self.turn_task = None
        self.closed = False
        self.capture_ended = False
        self.pre_roll = deque(maxlen=9)
        self.voice_samples = 0
        self.demo_video = None
        self.last_saved_turn = None

    # 根据当前轮次及处理任务判断会话是否仍在工作
    @property
    def busy(self):
        return self.turn_task is not None and not self.turn_task.done()

    # 保存麦克风轨并启动接收任务，后续帧由 receive 持续消费
    def attach(self, track):
        if self.closed or self.asr_task is not None:
            return
        if self.audio_capture_task is None or self.audio_capture_task.done():
            self.capture_ended = False
            if self.streaming_asr:
                self.asr_task = asyncio.create_task(self.audio_input.stream_input(self))
            if self.reply_stream is not None and self.render_task is None:
                self.render_task = asyncio.create_task(self.render_output())
            self.audio_capture_task = asyncio.create_task(self.audio_input.receive(self, track))

    def on_asr_segment(self, event):
        if self.closed or self.capture_ended:
            return
        index = event.get("index")
        kind = event.get("slice_type")
        text = (event.get("text") or "").strip()
        if type(index) is not int or index < self.asr_segment or kind not in (0, 1, 2) or not text:
            return
        if index > self.asr_segment:
            self.asr_segment = index
            if self.busy and self.current_turn.recording:
                self.asr_turn = None
                return
            previous = self.turn_task if self.busy else None
            if previous is not None and self.current_turn.trace.status in ("processing", "playing"):
                self.interrupt_reply(index)
            self.asr_turn = self.open_turn(streaming=True, previous=previous)
            self.asr_turn.trace.mark("asr.start", segment=index)
            self.asr_turn.trace.mark("asr.first_text")
        turn = self.asr_turn
        if turn is None or not turn.recording:
            return
        if kind != 2:
            turn.trace.asr_preview = (turn.trace.asr_preview + text)[-500:]
            return
        start, end = event.get("start_time"), event.get("end_time")
        # 没有在线预览的极短分段可能沿用上一段的 start_time。
        if turn.trace.asr_preview and type(start) is int and type(end) is int and 0 <= start <= end:
            turn.total = (end - start) * 32
        if turn.total > INPUT_LIMIT:
            turn.end("duration_limit")
            return
        turn.trace.asr_preview = text[-500:]
        turn.transcript.set_result(text)
        turn.end("vad_silence")

    def interrupt_reply(self, segment):
        self.current_turn.trace.mark("reply.interrupted", segment=segment)
        self.playback = None
        if self.reply_stream is not None:
            self.reply_stream.stop_reply(self.reply_stream.reply)
        if self.current_turn.running:
            self.turn_task.cancel()

    # 根据音量触发自动开轮，并记录最后有声时间用于延迟诊断
    def process_input(self, data, sample_rate):
        if not data:
            return
        if self.busy and not self.current_turn.recording:
            return
        samples = memoryview(data).cast("h")
        voiced = sum(value * value for value in samples) >= len(samples) * VAD_RMS**2
        if not self.busy:
            # 回填触发前的几帧，避免连续有声判定截掉句首。
            self.pre_roll.append(data)
            self.voice_samples = self.voice_samples + len(samples) if voiced else 0
            if self.voice_samples < VAD_START_MS * 16 or not self.connection.connected:
                return
            turn = self.open_turn(auto_endpoint=True)
            turn.trace.mark("input.vad_start")
            for part in self.pre_roll:
                turn.push(part, sample_rate)
            self.pre_roll.clear()
            self.voice_samples = 0
        else:
            turn = self.current_turn
            turn.push(data, sample_rate)
        if not turn.recording:
            return
        if voiced:
            turn.last_voice_ms = round((time.perf_counter() - turn.trace.started) * 1000, 2)

    # 创建本轮状态与诊断，并记录开始时的 RTP 计数基线
    def open_turn(self, *, auto_endpoint=False, streaming=False, previous=None):
        self.current_turn = Turn(self.id, streaming=streaming)
        conversation = Conversation(self, self.current_turn)
        self.turn_task = asyncio.create_task(
            conversation.process_turn(auto_endpoint=auto_endpoint, previous=previous)
        )
        return self.current_turn

    # 校验当前连接和录音状态，开始手动轮次并返回快照
    def begin(self):
        if self.direct_stream is not None:
            raise ValueError("原声直驱会话持续收音")
        if self.streaming_asr:
            raise ValueError("自动识别会话由 FunASR 分轮")
        if not self.connection.connected or self.audio_capture_task is None or self.audio_capture_task.done():
            raise ValueError("请等待音频输入和媒体连接")
        if self.busy:
            raise ValueError("上一轮还在处理")
        return self.open_turn().trace.snapshot()

    async def render_output(self):
        stream = self.reply_stream
        url = URL(self.settings.direct_render_url).update_query(reply="1")
        while True:
            try:
                stream.state = "connecting"
                await stream.exchange(self.providers.http, url, stream.audio())
            except Exception as error:
                stream.state = "failed"
                LOG.warning("Conversation Renderer for session %s ended: %s", self.id, type(error).__name__)
                if stream.reply is not None:
                    stream.reply.failed = True
                    stream.reply.rendered.set()
            finally:
                stream.pairs.clear()
                stream.tail = None
            await asyncio.sleep(1)

    # 幂等关闭会话，停止录音与任务、关闭连接并完成诊断清理
    async def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            await self._stop_tasks()
        finally:
            await self.connection.close()

    async def _stop_tasks(self):
        if self.current_turn:
            self.current_turn.end("session_closed")
        if self.audio_capture_task and not self.audio_capture_task.done():
            self.audio_capture_task.cancel()
        if self.busy and self.current_turn.running:
            self.turn_task.cancel()
        if self.render_task is not None:
            self.render_task.cancel()
        await asyncio.gather(
            *(task for task in (self.audio_capture_task, self.turn_task, self.render_task) if task),
            return_exceptions=True,
        )
        if self.asr_task:
            self.audio_input.end_asr_input()
            try:
                await asyncio.wait_for(self.asr_task, timeout=5)
            except TimeoutError:
                LOG.warning("Timed out closing FunASR stream for session %s", self.id)
        if self.current_turn and self.last_saved_turn != self.current_turn.trace.identifier:
            trace = self.current_turn.trace
            if trace.status in ("recording", "processing", "playing"):
                trace.status = "cancelled"
                trace.mark("cancelled", at="media")
            await trace.save(self.settings.data_dir)
            self.last_saved_turn = trace.identifier
