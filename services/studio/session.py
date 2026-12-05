# 单连接的对话状态机：录音、识别、生成、合成、播放和清理
# 输入转成 16 kHz 单声道 PCM，自动模式按能量与静音时长分轮；同一会话串行处理回复
import asyncio
import logging
import time
import uuid
from collections import deque

from aiortc.mediastreams import MediaStreamError
from av import AudioResampler

from .diagnostics import Trace
from .media import Playback
from .providers import ProviderError
from .rtc.rtc_diagnostics import RtcDiagnostics

LOG = logging.getLogger(__name__)
# 16 kHz × 2 字节 × 15 秒，限制单轮输入 PCM 总量
INPUT_LIMIT = 16000 * 2 * 15
# 队列帧数上限之外另留终止标记位置，避免积压时无法结束消费
BUFFERED_FRAMES = 100
# 自动分轮的能量门槛；下方持续语音和静音时长单位均为毫秒
VAD_RMS = 350
VAD_START_MS = 60
VAD_END_MS = 650


class Turn:
    """一轮录音的 PCM 队列、结束条件和诊断记录。"""

    def __init__(self, session):
        self.trace = Trace(session, uuid.uuid4().hex)
        # 留一个位置给结束标记，录音积压时 ASR 仍能读到终止信号。
        self.audio = asyncio.Queue(maxsize=BUFFERED_FRAMES + 1)
        self.total = 0
        self.recording = True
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
            self.audio.put_nowait(None)


class Session:
    """管理一条 WebRTC 连接及其串行对话轮次。"""

    def __init__(self, pc, providers, settings, *, auto=False):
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
        self.auto = auto
        self.playback = None
        self.turn = None
        self.capture = None
        self.job = None
        self.closed = False
        self.capture_ended = False
        self.resampler = AudioResampler(format="s16", layout="mono", rate=16000)
        self.pre_roll = deque(maxlen=9)
        self.voice_samples = 0
        self.silence_samples = 0
        self.demo_video = None
        self.last_saved_turn = None

    # 根据当前轮次及处理任务判断会话是否仍在工作
    @property
    def busy(self):
        return self.job is not None and not self.job.done()

    # 保存麦克风轨并启动接收任务，后续帧由 receive 持续消费
    def attach(self, track):
        if self.capture is None or self.capture.done():
            self.capture_ended = False
            self.capture = asyncio.create_task(self.receive(track))

    # 持续读取浏览器音频帧，重采样后交给输入处理流程
    async def receive(self, track):
        try:
            while True:
                frame = await track.recv()
                if not self.auto and not (self.turn and self.turn.recording):
                    continue
                for output in self.resampler.resample(frame):
                    data = bytes(output.planes[0])[:output.samples * 2]
                    if self.auto:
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

    # 累计音量与静音时长，在自动模式下触发开始录音或句尾结束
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
            turn = self.open_turn()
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
            self.silence_samples = 0
        else:
            self.silence_samples += len(samples)
            if self.silence_samples >= VAD_END_MS * 16:
                turn.end("vad_silence")

    # 创建本轮状态与诊断，并记录开始时的 RTP 计数基线
    def open_turn(self):
        self.silence_samples = 0
        self.turn = Turn(self.id)
        self.job = asyncio.create_task(self.process(self.turn))
        return self.turn

    # 校验当前连接和录音状态，开始手动轮次并返回快照
    def begin(self):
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
        self.playback = Playback(
            starts=asyncio.get_running_loop().time() + 0.04,
            pcm=pcm, video=video, trace=trace, finished=finished,
        )
        trace.status = "playing"
        trace.mark("media.start")
        trace.mark("media.scheduled")

    async def process(self, turn):
        """从识别到媒体回传运行一轮，并持久化最终诊断。"""
        trace = turn.trace
        stage = "asr"
        try:
            async with asyncio.timeout(150):
                trace.mark("media.rtp_start", streams=await self.rtp_snapshot())
                trace.mark("asr.start")
                text = await self.providers.recognize(turn.audio, trace)
                if turn.overloaded:
                    raise ProviderError("asr_input_overload")
                trace.mark("asr.end", characters=len(text))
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
        if self.busy and self.turn.trace.status not in ("complete", "failed", "cancelled"):
            self.job.cancel()
        await asyncio.gather(*(task for task in (self.capture, self.job) if task),
                             return_exceptions=True)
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
