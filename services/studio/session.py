# 单连接的对话状态机：录音、识别、生成、合成、播放和清理
# 输入转成 16 kHz 单声道 PCM，按配置逐轮识别或使用会话级 FunASR 分段
import asyncio
import logging
import time
import uuid
from collections import deque

from aiortc.mediastreams import MediaStreamError
from av import AudioResampler
from yarl import URL

from .diagnostics import Trace
from .direct import DirectStream, RenderedReply, ReplyStream, resample_reply
from .echo import PlaybackEcho
from .media import Playback
from .providers import ProviderError
from .rtc.rtc_diagnostics import RtcDiagnostics

LOG = logging.getLogger(__name__)
# 16 kHz × 2 字节 × 15 秒，限制单轮输入 PCM 总量
INPUT_LIMIT = 16000 * 2 * 15
# 队列帧数上限之外另留终止标记位置，避免积压时无法结束消费
BUFFERED_FRAMES = 100
# 自动开轮的能量门槛和持续有声时长
VAD_RMS = 350
VAD_START_MS = 60
DEMO_DIRECT_VIDEO_OFFSET_MS = 40


class Turn:
    """一轮录音的 PCM 队列、结束条件和诊断记录。"""

    def __init__(self, session, *, streaming=False):
        self.trace = Trace(session, uuid.uuid4().hex)
        # 留一个位置给结束标记，录音积压时 ASR 仍能读到终止信号。
        self.audio = None if streaming else asyncio.Queue(maxsize=BUFFERED_FRAMES + 1)
        self.transcript = asyncio.get_running_loop().create_future() if streaming else None
        self.total = 0
        self.recording = True
        self.running = False
        self.overloaded = False
        self.last_voice_ms = None
        self.timer = asyncio.get_running_loop().call_later(15, self.end, "duration_limit")

    # 将输入 PCM 放入有界录音队列，达到容量或时长限制时终止本轮录音
    def push(self, data, input_rate):
        if not self.recording:
            return
        if self.audio.qsize() >= BUFFERED_FRAMES:
            self.overloaded = True
            self.end("asr_backpressure")
            return
        data = data[:INPUT_LIMIT - self.total]
        if not self.total:
            self.trace.mark("input.first_frame", input_rate=input_rate)
        self.audio.put_nowait(data)
        self.total += len(data)
        if self.total >= INPUT_LIMIT:
            self.end("duration_limit")

    # 结束当前录音并投递终止标记，使 ASR 消费端能够退出等待
    def end(self, reason="user"):
        if self.recording:
            self.recording = False
            self.timer.cancel()
            self.trace.status = "processing"
            if self.last_voice_ms is not None:
                self.trace.events.append({"stage": "input.last_voice", "ms": self.last_voice_ms})
            self.trace.mark("input.end", reason=reason, audio_ms=self.total // 32)
            if self.transcript is None:
                self.audio.put_nowait(None)
            elif not self.transcript.done():
                self.transcript.set_result("")


class Session:
    """管理一条 WebRTC 连接及其串行对话轮次。"""

    def __init__(self, pc, providers, settings, *, auto=False, direct=False):
        self.id = uuid.uuid4().hex
        self.pc = pc
        self.rtc = None
        if settings.rtc_diagnostics:
            try:
                self.rtc = RtcDiagnostics(settings.data_dir, self.id)
                self.rtc.watch(pc)
            except OSError:
                LOG.exception("Unable to enable RTC diagnostics for %s", self.id)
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
            if not direct and getattr(settings, "render_reply_streaming", False) and settings.direct_render_url else None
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

    # 保存麦克风轨并启动接收任务，后续帧由 receive 持续消费
    def attach(self, track):
        if self.closed or self.asr_task is not None:
            return
        if self.capture is None or self.capture.done():
            self.capture_ended = False
            if self.streaming_asr:
                self.asr_task = asyncio.create_task(self.stream_input())
            if self.reply_stream is not None and self.render_task is None:
                self.render_task = asyncio.create_task(self.render_output())
            self.capture = asyncio.create_task(self.receive(track))

    # 持续读取浏览器音频帧，重采样后交给输入处理流程
    async def receive(self, track):
        if self.direct is not None:
            await self.receive_direct(track)
            return
        try:
            while True:
                frame = await track.recv()
                if not self.auto and not (self.turn and self.turn.recording):
                    continue
                for output in self.resampler.resample(frame):
                    data = bytes(output.planes[0])[:output.samples * 2]
                    if self.streaming_asr:
                        if not data:
                            continue
                        if self.asr_audio.qsize() >= BUFFERED_FRAMES:
                            raise ProviderError("asr_backpressure")
                        self.asr_audio.put_nowait(self.echo.filter(data))
                    elif self.auto:
                        self.process_input(data, frame.sample_rate)
                    elif self.turn and self.turn.recording:
                        self.turn.push(data, frame.sample_rate)
        except MediaStreamError:
            if self.turn is not None:
                self.turn.end("track_closed")
        except (ValueError, RuntimeError):
            if self.turn is not None:
                self.turn.overloaded = True
                self.turn.end("capture_failed")
        finally:
            self.capture_ended = True
            self.end_asr_input()

    async def receive_direct(self, track):
        self.direct.state = "connecting"
        try:
            await self.direct.run(self.providers.http, self.settings.direct_render_url, track, self.resampler)
        except MediaStreamError:
            pass
        except Exception as error:
            self.direct.state = "failed"
            LOG.warning("Direct Renderer stream for session %s ended: %s", self.id, error)
        finally:
            LOG.info("Direct session %s ended: pairs=%d held=%d longest_hold=%d idle_input=%d",
                     self.id, self.direct.received, self.direct.held_video_frames,
                     self.direct.longest_video_hold, self.direct.idle_input_pairs)
            self.direct.pairs.clear()
            self.capture_ended = True
            if self.direct.state != "failed":
                self.direct.state = "closed"

    def end_asr_input(self):
        if self.streaming_asr and not self.asr_input_ended:
            self.asr_input_ended = True
            self.asr_audio.put_nowait(None)

    async def stream_input(self):
        try:
            await self.providers.stream_recognize(self.asr_audio, self.id, self.on_asr_segment)
        except Exception as error:
            LOG.warning("FunASR stream for session %s ended: %s", self.id, type(error).__name__)
            self.capture_ended = True
            if self.asr_turn and self.asr_turn.recording:
                self.asr_turn.end("asr_stream_closed")
            if self.capture and not self.capture.done():
                self.capture.cancel()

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
            if self.busy and self.turn.recording:
                self.asr_turn = None
                return
            previous = self.job if self.busy else None
            if previous is not None and self.turn.trace.status in ("processing", "playing"):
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
        self.turn.trace.mark("reply.interrupted", segment=segment)
        self.playback = None
        if self.reply_stream is not None:
            self.reply_stream.stop_reply(self.reply_stream.reply)
        if self.turn.running:
            self.job.cancel()

    # 根据音量触发自动开轮，并记录最后有声时间用于延迟诊断
    def process_input(self, data, sample_rate):
        if not data:
            return
        if self.busy and not self.turn.recording:
            return
        samples = memoryview(data).cast("h")
        voiced = sum(value * value for value in samples) >= len(samples) * VAD_RMS ** 2
        if not self.busy:
            # 回填触发前的几帧，避免连续有声判定截掉句首。
            self.pre_roll.append(data)
            self.voice_samples = self.voice_samples + len(samples) if voiced else 0
            if self.voice_samples < VAD_START_MS * 16 or self.pc.connectionState != "connected":
                return
            turn = self.open_turn(auto_endpoint=True)
            turn.trace.mark("input.vad_start")
            for part in self.pre_roll:
                turn.push(part, sample_rate)
            self.pre_roll.clear()
            self.voice_samples = 0
        else:
            turn = self.turn
            turn.push(data, sample_rate)
        if not turn.recording:
            return
        if voiced:
            turn.last_voice_ms = round((time.perf_counter() - turn.trace.started) * 1000, 2)

    # 创建本轮状态与诊断，并记录开始时的 RTP 计数基线
    def open_turn(self, *, auto_endpoint=False, streaming=False, previous=None):
        self.turn = Turn(self.id, streaming=streaming)
        self.job = asyncio.create_task(self.process(self.turn, auto_endpoint=auto_endpoint, previous=previous))
        return self.turn

    # 校验当前连接和录音状态，开始手动轮次并返回快照
    def begin(self):
        if self.direct is not None:
            raise ValueError("原声直驱会话持续收音")
        if self.streaming_asr:
            raise ValueError("自动识别会话由 FunASR 分轮")
        if self.pc.connectionState != "connected" or self.capture is None or self.capture.done():
            raise ValueError("请等待麦克风和 WebRTC 连接")
        if self.busy:
            raise ValueError("上一轮还在处理")
        return self.open_turn().trace.snapshot()

    # 提取连接当前的 RTP 计数，供诊断计算本轮变化量
    async def rtp_snapshot(self):
        fields = ("type", "kind", "ssrc", "packetsSent", "packetsReceived", "packetsLost", "jitter")
        reports = await self.pc.getStats()
        return [{key: getattr(row, key) for key in fields if hasattr(row, key)}
                for row in reports.values() if row.type.endswith("rtp")]

    # 为已结束的录音安排异步处理任务，并维护任务引用以便清理
    def schedule(self, trace, video, pcm, *, finished=True):
        if self.settings.demo_mode_picker and self.idle_video is None:
            self.idle_video = video.frames[0]
        self.playback = Playback(
            starts=asyncio.get_running_loop().time() + 0.04,
            pcm=pcm, video=video, trace=trace, finished=finished,
        )
        trace.status = "playing"
        trace.mark("media.start")
        trace.mark("media.scheduled")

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

    async def stream_reply(self, text, trace):
        stream = self.reply_stream
        reply = stream.reply = RenderedReply(trace)
        held_video_frames = stream.held_video_frames
        sentences = asyncio.Queue(maxsize=2)
        pcm = asyncio.Queue(maxsize=4)

        async def synthesize():
            await self.providers.synthesize_sentences(sentences, trace, on_chunk_async=pcm.put)
            await pcm.put(None)

        try:
            trace.mark("render.start")
            async with asyncio.TaskGroup() as group:
                group.create_task(self.providers.queue_reply_sentences(text, trace, sentences))
                group.create_task(synthesize())
                group.create_task(reply.enqueue(resample_reply(pcm, self.settings.tts_sample_rate)))
                group.create_task(stream.play_to_end(reply))
            sent = {event["stage"] for event in trace.events}
            if not {"media.audio_first_frame", "media.video_first_frame"} <= sent:
                raise ProviderError("media_sender_inactive")
            trace.mark("media.end", held_video_frames=stream.held_video_frames - held_video_frames)
        finally:
            stream.stop_reply(reply)

    async def process(self, turn, *, auto_endpoint=False, previous=None):
        """从识别到媒体回传运行一轮，并持久化最终诊断。"""
        trace = turn.trace
        stage = "asr"
        try:
            # 新轮已经可以接收 FunASR 结果，生成回复前等旧轮释放媒体资源。
            if previous is not None:
                await asyncio.gather(previous, return_exceptions=True)
            if self.closed or self.turn is not turn:
                raise asyncio.CancelledError
            turn.running = True
            async with asyncio.timeout(150):
                trace.mark("media.rtp_start", streams=await self.rtp_snapshot())
                if turn.transcript is not None:
                    text = await asyncio.shield(turn.transcript)
                    if not text:
                        raise ProviderError("asr_no_speech")
                else:
                    trace.mark("asr.start")
                    on_endpoint = (lambda: turn.end("vad_silence")) if auto_endpoint else None
                    text = await self.providers.recognize(turn.audio, trace, on_endpoint=on_endpoint)
                if turn.overloaded:
                    raise ProviderError("asr_input_overload")
                trace.mark("asr.end", characters=len(text))
                if self.reply_stream is not None:
                    stage = "reply_stream"
                    await self.stream_reply(text, trace)
                    trace.status = "complete"
                    return
                sentence_streaming = self.settings.tts_sentence_streaming and not self.settings.render_url
                if not sentence_streaming:
                    stage = "llm"
                    trace.mark("llm.start")
                    reply = await self.providers.reply(text, trace)
                    trace.mark("llm.end", characters=len(reply))
                if not self.settings.render_url:
                    stage = "render"
                    trace.mark("render.start")
                    if self.demo_video is None:
                        self.demo_video = await self.providers.render(b"", trace)
                    else:
                        trace.mark("render.demo_video", cached=True)
                    trace.mark("render.end", frames=len(self.demo_video.frames))
                    pending = bytearray()

                    # 把 TTS 接收中的 PCM 加入播放缓冲，允许尚未接收完就开始回传
                    def receive_pcm(data):
                        if self.turn is not turn:
                            return
                        # 播放轨读取同一个缓冲区，后续 PCM 可以边合成边追加。
                        pending.extend(data)
                        enough_pcm = sentence_streaming or len(pending) >= self.settings.tts_sample_rate * 24 // 100
                        if self.playback is None and enough_pcm:
                            self.schedule(trace, self.demo_video, pending, finished=False)

                    stage = "tts"
                    if sentence_streaming:
                        # 有界队列让 LLM 的切句速度跟随 TTS 的消费速度。
                        sentences = asyncio.Queue(maxsize=2)
                        try:
                            async with asyncio.TaskGroup() as group:
                                llm = group.create_task(self.providers.queue_reply_sentences(text, trace, sentences))
                                tts = group.create_task(self.providers.synthesize_sentences(sentences, trace, receive_pcm))
                        except ExceptionGroup:
                            if not llm.cancelled() and llm.exception() is not None:
                                stage = "llm"
                                llm.result()
                            if not tts.cancelled():
                                tts.result()
                            raise
                        pcm = pending
                    else:
                        trace.mark("tts.start")
                        pcm = await self.providers.synthesize(reply, trace, receive_pcm)
                        trace.mark("tts.end", bytes=len(pcm))
                    if self.playback is None:
                        self.schedule(trace, self.demo_video, pending)
                    else:
                        self.playback.finished = True
                else:
                    # 口型推理需要整轮 WAV，合成和渲染结束后再安排播放。
                    stage = "tts"
                    trace.mark("tts.start")
                    pcm = await self.providers.synthesize(reply, trace)
                    trace.mark("tts.end", bytes=len(pcm))
                    stage = "render"
                    trace.mark("render.start")
                    video = await self.providers.render(pcm, trace)
                    trace.mark("render.end", frames=len(video.frames))
                    self.schedule(trace, video, pcm)
                stage = "media"
                audio_seconds = len(pcm) / (self.settings.tts_sample_rate * 2)
                await asyncio.wait_for(self.playback.audio_done.wait(), max(17, audio_seconds + 2))
                await asyncio.sleep(0.15)
                sent = {event["stage"] for event in trace.events}
                if not {"media.audio_first_frame", "media.video_first_frame"} <= sent:
                    raise ProviderError("media_sender_inactive")
                trace.mark("media.end", underrun_frames=self.playback.underrun_frames)
                trace.status = "complete"
        except asyncio.CancelledError:
            turn.end("cancelled")
            trace.status = "cancelled"
            trace.mark("cancelled", at=stage)
            raise
        except Exception as error:
            turn.end("failed")
            trace.status = "failed"
            reason = str(error) if isinstance(error, ProviderError) else type(error).__name__
            trace.mark("failure", at=stage, error=reason)
            LOG.warning("Turn %s failed at %s (%s)", trace.identifier, stage, reason)
        finally:
            turn.running = False
            self.playback = None
            try:
                trace.mark("media.rtp", ice=self.pc.iceConnectionState, streams=await self.rtp_snapshot())
            except Exception:
                LOG.exception("Unable to collect final RTP statistics")
            await trace.save(self.settings.data_dir)
            self.last_saved_turn = trace.identifier

    # 幂等关闭会话，停止录音与任务、关闭连接并完成诊断清理
    async def close(self):
        if self.closed:
            return
        self.closed = True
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
        try:
            await self.pc.close()
        finally:
            if self.rtc:
                await self.rtc.close()
