"""单连接的初始化、任务持有与关闭。"""

import asyncio
import logging
import uuid
from collections import deque

from av import AudioResampler

from ..renderer.direct import DirectStream
from ..renderer.reply import ReplyStream
from ..media.echo import PlaybackEcho
from ..media.connection import MediaConnection
from .conversation import ConversationMixin, VAD_RMS, VAD_START_MS
from .input import AudioInputMixin
from .turn import BUFFERED_FRAMES, INPUT_LIMIT, Turn


LOG = logging.getLogger(__name__)
DEMO_DIRECT_VIDEO_OFFSET_MS = 40


class Session(AudioInputMixin, ConversationMixin):
    """每条媒体连接独立持有输入、对话轮次和播放缓冲。"""

    def __init__(self, connection: MediaConnection, providers, settings, *, auto=False, direct=False, video=True):
        self.id = uuid.uuid4().hex
        self.connection = connection
        self.video = video
        self.providers = providers
        self.settings = settings
        self.direct = None
        if direct:
            delay_ms = settings.direct_video_delay_ms
            if settings.demo_mode_picker:
                delay_ms += DEMO_DIRECT_VIDEO_OFFSET_MS
            self.direct = DirectStream(video_delay=delay_ms / 1000)
        self.reply_stream = (
            ReplyStream(video_delay=settings.direct_video_delay_ms / 1000)
            if video and not direct and getattr(settings, "render_reply_streaming", False) and settings.direct_render_url else None
        )
        self.auto = auto and not direct
        self.streaming_asr = self.auto and settings.asr_session_streaming
        self.echo = PlaybackEcho() if self.streaming_asr else None
        self.asr_audio = asyncio.Queue(maxsize=BUFFERED_FRAMES + 1) if self.streaming_asr else None
        self.asr_task = None
        self.render_task = None
        self.asr_input_ended = False
        self.asr_segment = -1
        self.asr_turn = None
        self.playback = None
        self.idle_video = None
        self.turn = None
        self.capture = None
        self.job = None
        self.closed = False
        self.capture_ended = False
        self.resampler = AudioResampler(format="s16", layout="mono", rate=16000)
        self.pre_roll = deque(maxlen=9)
        self.voice_samples = 0
        self.demo_video = None
        self.last_saved_turn = None

    # 根据当前轮次及处理任务判断会话是否仍在工作
    @property
    def busy(self):
        return self.job is not None and not self.job.done()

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
        if self.turn:
            self.turn.end("session_closed")
        if self.capture and not self.capture.done():
            self.capture.cancel()
        if self.busy and self.turn.running:
            self.job.cancel()
        if self.render_task is not None:
            self.render_task.cancel()
        await asyncio.gather(*(task for task in (self.capture, self.job, self.render_task) if task),
                             return_exceptions=True)
        if self.asr_task:
            self.end_asr_input()
            try:
                await asyncio.wait_for(self.asr_task, timeout=5)
            except TimeoutError:
                LOG.warning("Timed out closing FunASR stream for session %s", self.id)
        if self.turn and self.last_saved_turn != self.turn.trace.identifier:
            trace = self.turn.trace
            if trace.status in ("recording", "processing", "playing"):
                trace.status = "cancelled"
                trace.mark("cancelled", at="media")
            await trace.save(self.settings.data_dir)
            self.last_saved_turn = trace.identifier
