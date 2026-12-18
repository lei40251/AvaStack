"""轮次切换、打断、回复生成及播放调度。"""

import asyncio
import logging

from ..media.playback import Playback
from ..providers.errors import ProviderError
from ..renderer.reply_stream import RenderedReply, resample_reply
from .turn import Turn

LOG = logging.getLogger(__name__)


class Conversation:
    """只处理一轮回复。打断时，新旧任务各自保留阶段和诊断信息。"""

    def __init__(self, session, turn: Turn):
        self.session = session
        self.turn = turn
        self.settings = session.settings
        self.providers = session.providers
        self.stage = "asr"

    def schedule(self, trace, video, pcm, *, finished=True):
        if video is not None and self.settings.demo_mode_picker and self.session.idle_video is None:
            self.session.idle_video = video.frames[0]
        self.session.playback = Playback(
            starts=asyncio.get_running_loop().time() + 0.04,
            pcm=pcm,
            video=video,
            trace=trace,
            finished=finished,
        )
        trace.status = "playing"
        trace.mark("media.start")
        trace.mark("media.scheduled")

    async def stream_reply(self, text, trace):
        stream = self.session.reply_stream
        reply = stream.reply = RenderedReply(trace)
        held_video_frames = stream.held_video_frames
        sentences = asyncio.Queue(maxsize=2)
        pcm = asyncio.Queue(maxsize=4)

        async def synthesize():
            await self.providers.tts.synthesize_sentences(sentences, trace, on_chunk_async=pcm.put)
            await pcm.put(None)

        try:
            trace.mark("render.start")
            async with asyncio.TaskGroup() as group:
                group.create_task(self.providers.llm.queue_reply_sentences(text, trace, sentences))
                group.create_task(synthesize())
                group.create_task(reply.enqueue(resample_reply(pcm, self.settings.tts_sample_rate)))
                group.create_task(stream.play_to_end(reply))
            sent = {event["stage"] for event in trace.events}
            if not {"media.audio_first_frame", "media.video_first_frame"} <= sent:
                raise ProviderError("media_sender_inactive")
            trace.mark("media.end", held_video_frames=stream.held_video_frames - held_video_frames)
        finally:
            stream.stop_reply(reply)

    async def recognize(self, auto_endpoint):
        turn = self.turn
        trace = turn.trace
        if turn.transcript is not None:
            text = await asyncio.shield(turn.transcript)
            if not text:
                raise ProviderError("asr_no_speech")
        else:
            trace.mark("asr.start")
            on_endpoint = (lambda: turn.end("vad_silence")) if auto_endpoint else None
            text = await self.providers.asr.recognize(turn.audio, trace, on_endpoint=on_endpoint)
        if turn.overloaded:
            raise ProviderError("asr_input_overload")
        trace.mark("asr.end", characters=len(text))

        return text

    async def prepare_demo_video(self, trace):
        self.stage = "render"
        trace.mark("render.start")
        if self.session.demo_video is None:
            self.session.demo_video = await self.providers.renderer.render(b"", trace)
        else:
            trace.mark("render.demo_video", cached=True)
        trace.mark("render.end", frames=len(self.session.demo_video.frames))

    async def synthesize_and_play(self, text, reply, trace, sentence_streaming):
        pending = bytearray()

        # 把 TTS 接收中的 PCM 加入播放缓冲，允许尚未接收完就开始回传
        def receive_pcm(data):
            if self.session.current_turn is not self.turn:
                return
            # 播放轨读取同一个缓冲区，后续 PCM 可以边合成边追加。
            pending.extend(data)
            enough_pcm = sentence_streaming or len(pending) >= self.settings.tts_sample_rate * 24 // 100
            if self.session.playback is None and enough_pcm:
                self.schedule(trace, self.session.demo_video, pending, finished=False)

        self.stage = "tts"
        if sentence_streaming:
            # 有界队列让 LLM 的切句速度跟随 TTS 的消费速度。
            sentences = asyncio.Queue(maxsize=2)
            try:
                async with asyncio.TaskGroup() as group:
                    llm = group.create_task(self.providers.llm.queue_reply_sentences(text, trace, sentences))
                    tts = group.create_task(
                        self.providers.tts.synthesize_sentences(sentences, trace, receive_pcm)
                    )
            except ExceptionGroup:
                if not llm.cancelled() and llm.exception() is not None:
                    self.stage = "llm"
                    llm.result()
                if not tts.cancelled():
                    tts.result()
                raise
            pcm = pending
        else:
            trace.mark("tts.start")
            pcm = await self.providers.tts.synthesize(reply, trace, receive_pcm)
            trace.mark("tts.end", bytes=len(pcm))
        if self.session.playback is None:
            self.schedule(trace, self.session.demo_video, pending)
        else:
            self.session.playback.finished = True

        return pcm

    async def render_batch(self, reply, trace):
        # 口型推理需要整轮 WAV，合成和渲染结束后再安排播放。
        self.stage = "tts"
        trace.mark("tts.start")
        pcm = await self.providers.tts.synthesize(reply, trace)
        trace.mark("tts.end", bytes=len(pcm))
        self.stage = "render"
        trace.mark("render.start")
        video = await self.providers.renderer.render(pcm, trace)
        trace.mark("render.end", frames=len(video.frames))
        self.schedule(trace, video, pcm)

        return pcm

    async def wait_for_playback(self, pcm, trace):
        self.stage = "media"
        audio_seconds = len(pcm) / (self.settings.tts_sample_rate * 2)
        await asyncio.wait_for(self.session.playback.audio_done.wait(), max(17, audio_seconds + 2))
        await asyncio.sleep(0.15)
        sent = {event["stage"] for event in trace.events}
        if "media.audio_first_frame" not in sent or (
            self.session.video_enabled and "media.video_first_frame" not in sent
        ):
            raise ProviderError("media_sender_inactive")
        trace.mark("media.end", underrun_frames=self.session.playback.underrun_frames)
        trace.status = "complete"

    async def process_turn(self, *, auto_endpoint=False, previous=None):
        """从识别到媒体回传运行一轮，并持久化最终诊断。"""
        turn = self.turn
        trace = turn.trace
        try:
            # 新轮已经可以接收 FunASR 结果，生成回复前等旧轮释放媒体资源。
            if previous is not None:
                await asyncio.gather(previous, return_exceptions=True)
            if self.session.closed or self.session.current_turn is not turn:
                raise asyncio.CancelledError
            turn.running = True
            async with asyncio.timeout(150):
                trace.mark("media.rtp_start", streams=await self.session.connection.rtp_snapshot())

                text = await self.recognize(auto_endpoint)
                if self.session.reply_stream is not None:
                    self.stage = "reply_stream"
                    await self.stream_reply(text, trace)
                    trace.status = "complete"
                    return

                render_video = self.session.video_enabled and bool(self.settings.render_url)
                sentence_streaming = self.settings.tts_sentence_streaming and not render_video
                reply = None
                if not sentence_streaming:
                    self.stage = "llm"
                    trace.mark("llm.start")
                    reply = await self.providers.llm.reply(text, trace)
                    trace.mark("llm.end", characters=len(reply))

                if render_video:
                    pcm = await self.render_batch(reply, trace)
                else:
                    if self.session.video_enabled:
                        await self.prepare_demo_video(trace)
                    pcm = await self.synthesize_and_play(text, reply, trace, sentence_streaming)
                await self.wait_for_playback(pcm, trace)
        except asyncio.CancelledError:
            turn.end("cancelled")
            trace.status = "cancelled"
            trace.mark("cancelled", at=self.stage)
            raise
        except Exception as error:
            turn.end("failed")
            trace.status = "failed"
            reason = str(error) if isinstance(error, ProviderError) else type(error).__name__
            trace.mark("failure", at=self.stage, error=reason)
            LOG.warning("Turn %s failed at %s (%s)", trace.identifier, self.stage, reason)
        finally:
            turn.running = False
            self.session.playback = None
            try:
                trace.mark(
                    "media.rtp",
                    streams=await self.session.connection.rtp_snapshot(),
                    **self.session.connection.trace_fields(),
                )
            except Exception:
                LOG.exception("Unable to collect final RTP statistics")
            await trace.save(self.settings.data_dir)
            self.session.last_saved_turn = trace.identifier
