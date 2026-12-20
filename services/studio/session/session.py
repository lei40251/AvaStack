"""单连接的初始化、任务持有与关闭。

功能：单个连接会话的初始化、任务持有与关闭。
上游：session/session_manager.py。
下游：media/connection.py、media/echo.py、renderer/direct_stream.py、renderer/reply_stream.py、session/audio_input.py、session/conversation.py、session/turn.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import logging  # 标准库 logging：日志记录
import os  # 标准库 os：环境变量与系统接口
import uuid  # 标准库 uuid：生成唯一 ID
from pathlib import Path  # 标准库 pathlib：文件路径

from yarl import URL  # 第三方 yarl：URL 解析与拼接

from ..media.connection import MediaConnection  # 项目内：媒体连接协议 MediaConnection
from ..media.echo import PlaybackEcho  # 项目内：回声消除 PlaybackEcho
from ..renderer.direct_stream import DirectStream  # 项目内：直驱渲染流 DirectStream
from ..renderer.reply_stream import ReplyStream  # 项目内：回复渲染流/重采样
from .audio_input import AudioInput  # 项目内：音频输入 AudioInput
from .conversation import Conversation  # 项目内：对话轮次 Conversation
from .turn import INPUT_LIMIT, Turn  # 项目内：轮次 Turn

LOG = logging.getLogger(__name__)
# 原声直驱 Demo 的视频额外发送补偿，缓和音视频不同的编解码及传输开销
DEMO_DIRECT_VIDEO_OFFSET_MS = 40


class Session:
    """每条媒体连接独立持有输入、对话轮次和播放缓冲。"""

    # 每个 Session 对应一条 WebRTC 或 SIP 连接；direct 表示原声直驱，video 表示是否需要视频下行
    def __init__(
        self, connection: MediaConnection, providers, settings, *, direct=False, video=True
    ):
        # uuid4 生成随机唯一标识，hex 取不带连字符的32位字符串
        self.id = uuid.uuid4().hex
        self.connection = connection
        self.video_enabled = video
        self.providers = providers
        self.settings = settings
        self.direct_stream = None
        # 低延迟模式需要环境开关及符合条件的单张照片头像
        low_latency = os.getenv("STUDIO_LOW_LATENCY_RENDER") == "1"
        if low_latency:
            # 从 Renderer URL 的查询参数读取头像 ID，容器内 /avatars 保存头像素材
            avatar_id = URL(settings.direct_render_url).query.get("avatar", "")
            crops = Path("/avatars") / avatar_id / "face_imgs"
            # sum 内的生成器逐个统计符合后缀的图片，只有恰好一张脸部裁图才使用低延迟路径
            low_latency = bool(avatar_id and crops.is_dir() and
                               sum(path.suffix.lower() in (".jpg", ".jpeg", ".png")
                                   for path in crops.iterdir()) == 1)
        # 直驱直接将用户音频交给 Renderer，不经过 FunASR、LLM、TTS
        if direct:
            delay_ms = settings.direct_video_delay_ms
            if settings.demo_mode_picker:
                delay_ms += DEMO_DIRECT_VIDEO_OFFSET_MS
            # 低延迟模式使用9个40毫秒配对时隙缓冲并接收原始 YUV；普通模式保留视频延迟补偿
            self.direct_stream = (DirectStream(video_delay=0, lead_slots=9, raw_frames=True)
                                  if low_latency else DirectStream(video_delay=delay_ms / 1000))
        # 流式回复仅在带视频的对话会话且配置实时 Renderer 时创建
        # getattr 提供缺失字段的默认值，纯音频对话和普通播放不需要 ReplyStream
        self.reply_stream = (
            ReplyStream(video_delay=0 if low_latency else settings.direct_video_delay_ms / 1000,
                        raw_frames=low_latency)
            if video
            and not direct
            and getattr(settings, "render_reply_streaming", False)
            and settings.direct_render_url
            else None
        )
        # 对话需要识别输入并抑制自己播报的回声；直驱不启动 ASR
        self.echo = None if direct else PlaybackEcho()
        self.audio_input = AudioInput(direct=direct)
        # 保存后台 Task 引用，避免重复启动，并在断线时取消、等待这些任务清理
        self.asr_task = None
        self.render_task = None
        # 分段索引从 -1 开始，确保 FunASR 第0段也会触发自动开轮
        self.asr_segment = -1
        self.asr_turn = None
        # playback 与 idle_video 为下行媒体状态；current_turn 指向当前语音轮次
        self.playback = None
        self.idle_video = None
        self.current_turn = None
        self.audio_capture_task = None
        self.turn_task = None
        # closed 是整个会话关闭，capture_ended 是音频输入停止；二者可能在不同时间发生
        self.closed = False
        self.capture_ended = False
        # demo_video 缓存默认视频；last_saved_turn 避免最后一轮诊断重复落盘
        self.demo_video = None
        self.last_saved_turn = None

    # 根据当前轮次及处理任务判断会话是否仍在工作
    # @property 使调用者可以写 session.busy 读取方法计算出的值，而不必加括号
    @property
    def busy(self):
        return self.turn_task is not None and not self.turn_task.done()

    # 保存麦克风轨并启动接收任务，后续帧由 receive 持续消费
    def attach(self, track):
        # 已关闭会话不再接收音轨；对话识别任务在整个 Session 中只创建一次
        if self.closed or self.asr_task is not None:
            return
        if self.audio_capture_task is None or self.audio_capture_task.done():
            self.capture_ended = False
            # 对话启动长期识别连接，create_task 将协程注册给事件循环并立即返回 Task
            if self.direct_stream is None:
                self.asr_task = asyncio.create_task(self.audio_input.stream_input(self))
            # 实时回复有独立 Renderer WebSocket，持续发送待机静音或合成语音
            if self.reply_stream is not None and self.render_task is None:
                self.render_task = asyncio.create_task(self.render_output())
            self.audio_capture_task = asyncio.create_task(self.audio_input.receive(self, track))

    # FunASR 收到分段事件时调用此同步回调，负责创建轮次、更新字幕和交付最终结果
    def on_asr_segment(self, event):
        if self.closed or self.capture_ended:
            return
        # index 为分段编号；slice_type 类型0、1为在线片段，2为最终离线文本
        index = event.get("index")
        kind = event.get("slice_type")
        # get 在键不存在时返回 None，or 空串使 strip 安全运行；strip 去掉首尾空白
        text = (event.get("text") or "").strip()
        # 检查分段索引、结果类型及文本；迟到的旧分段或空文字直接忽略
        if type(index) is not int or index < self.asr_segment or kind not in (0, 1, 2) or not text:
            return
        # 更大的分段编号表示开始一段新语音
        if index > self.asr_segment:
            self.asr_segment = index
            # 上一段仍等待自己的终稿时忽略新的分段，避免同时提交两个互相冲突的录音轮次
            if self.busy and self.current_turn.recording:
                self.asr_turn = None
                return
            # 保存旧处理任务，新轮可以先接收识别结果，但生成回复之前需要等待旧任务清理
            previous = self.turn_task if self.busy else None
            # 当旧轮正在生成或播放，新有效分段触发用户插话并停止旧回复
            if previous is not None and self.current_turn.trace.status in ("processing", "playing"):
                self.interrupt_reply(index)
            self.asr_turn = self.open_turn(previous=previous)
            # 新轮记录收到首个文字的时间，可能尚未说完
            self.asr_turn.trace.mark("asr.start", segment=index)
            self.asr_turn.trace.mark("asr.first_text")
        # 只处理仍在等待终稿的那个 Turn，重复的终稿或此前已忽略的分段不会再次提交
        turn = self.asr_turn
        if turn is None or not turn.recording:
            return
        # 在线文本只更新字幕预览；[-500:] 仅保留末尾最多500个字符
        if kind != 2:
            turn.trace.asr_preview = (turn.trace.asr_preview + text)[-500:]
            return
        # FunASR 提供的起止时间戳用于估算本轮 PCM 字节数；只有有可靠预览与时间戳时才使用
        start, end = event.get("start_time"), event.get("end_time")
        # 没有在线预览的极短分段可能沿用上一段的 start_time。
        if turn.trace.asr_preview and type(start) is int and type(end) is int and 0 <= start <= end:
            turn.total = (end - start) * 32
        # 超过单轮允许的音频长度时结束，不把该结果交给 LLM
        if turn.total > INPUT_LIMIT:
            turn.end("duration_limit")
            return
        # 离线终稿覆盖在线预览；set_result 唤醒 Conversation 正在 await 的 Future
        turn.trace.asr_preview = text[-500:]
        turn.transcript.set_result(text)
        turn.end("vad_silence")

    # 打断旧轮：清空普通播放引用并停止流式数字人的旧回复缓冲
    def interrupt_reply(self, segment):
        self.current_turn.trace.mark("reply.interrupted", segment=segment)
        self.playback = None
        if self.reply_stream is not None:
            self.reply_stream.stop_reply(self.reply_stream.reply)
        # 已经运行的旧任务才主动取消；尚未运行的旧任务会在开始时检查自己是否仍属当前轮
        if self.current_turn.running:
            self.turn_task.cancel()

    # 创建 FunASR 分段对应的轮次和处理任务
    def open_turn(self, *, previous=None):
        # 为新轮创建独立对象与异步处理任务，旧轮仍持有自己的 Turn，避免写错日志或结果
        self.current_turn = Turn(self.id)
        conversation = Conversation(self, self.current_turn)
        self.turn_task = asyncio.create_task(conversation.process_turn(previous=previous))
        return self.current_turn

    async def render_output(self):
        # reply=1 表示对话 Renderer 通道，待机期间仍持续送静音维持头像
        stream = self.reply_stream
        url = URL(self.settings.direct_render_url).update_query(reply="1")
        while True:
            # Renderer 意外关闭后标记失败并重连；用 Event 唤醒等待渲染完成的轮次以处理错误
            try:
                stream.state = "connecting"
                await stream.exchange(self.providers.http, url, stream.audio())
            except Exception as error:
                stream.state = "failed"
                # 说明：会话 %s 的对话 Renderer 流已结束：%s
                LOG.warning("Conversation Renderer for session %s ended: %s", self.id, type(error).__name__)
                if stream.reply is not None:
                    stream.reply.failed = True
                    stream.reply.rendered.set()
            # 重连前清理过期画面和尾时隙，避免续播上一条连接留下的数据
            finally:
                stream.pairs.clear()
                stream.tail = None
            await asyncio.sleep(1)

    # 幂等关闭会话，停止录音与任务、关闭连接并完成诊断清理
    # 幂等关闭，先清理业务任务，finally 无论正常或异常都释放底层媒体连接
    async def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            await self._stop_tasks()
        finally:
            await self.connection.close()

    # 依次解除本轮等待、取消采集与播放、等待任务清理、发送 ASR EOF 并补存最后诊断
    async def _stop_tasks(self):
        if self.current_turn:
            self.current_turn.end("session_closed")
        if self.audio_capture_task and not self.audio_capture_task.done():
            self.audio_capture_task.cancel()
        if self.busy and self.current_turn.running:
            self.turn_task.cancel()
        if self.render_task is not None:
            self.render_task.cancel()
        # 星号展开生成器，将所有存在的 Task 传给 gather；return_exceptions 允许其他清理继续
        await asyncio.gather(
            *(task for task in (self.audio_capture_task, self.turn_task, self.render_task) if task),
            return_exceptions=True,
        )
        # ASR 读取 None 后需发送 EOF 并等待服务端结束标记，最长等待5秒
        if self.asr_task:
            self.audio_input.end_asr_input()
            try:
                await asyncio.wait_for(self.asr_task, timeout=5)
            except TimeoutError:
                # 说明：关闭会话 %s 的 FunASR 流时超时
                LOG.warning("Timed out closing FunASR stream for session %s", self.id)
        # 若最后一轮仍未持久化则补记取消状态并落盘，断线日志也可以追溯
        if self.current_turn and self.last_saved_turn != self.current_turn.trace.identifier:
            trace = self.current_turn.trace
            if trace.status in ("recording", "processing", "playing"):
                trace.status = "cancelled"
                trace.mark("cancelled", at="media")
            await trace.save(self.settings.data_dir)
            self.last_saved_turn = trace.identifier
