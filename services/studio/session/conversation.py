"""轮次切换、打断、回复生成及播放调度。

功能：一轮对话：识别、生成、合成、播放调度及打断处理。
上游：session/session.py。
下游：media/playback.py、providers/errors.py、renderer/reply_stream.py、session/turn.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import logging  # 标准库 logging：日志记录

from ..media.playback import Playback  # 项目内：共享播放缓冲 Playback
from ..providers.errors import ProviderError  # 项目内：统一异常 ProviderError
from ..renderer.reply_stream import RenderedReply, resample_reply  # 项目内：回复渲染流/重采样
from .turn import Turn  # 项目内：轮次 Turn

LOG = logging.getLogger(__name__)


class Conversation:
    """只处理一轮回复。打断时，新旧任务各自保留阶段和诊断信息。"""

    # Conversation 固定负责一轮回复；即使 Session 创建下一轮，此对象仍引用原 Turn 及其诊断信息
    def __init__(self, session, turn: Turn):
        self.session = session
        self.turn = turn
        self.settings = session.settings
        self.providers = session.providers
        self.stage = "asr"

    # 普通播放把 PCM 与视频帧放在共享 Playback 中，下行音视频轨按统一起点读取
    def schedule(self, trace, video, pcm, *, finished=True):
        if video is not None and self.settings.demo_mode_picker and self.session.idle_video is None:
            self.session.idle_video = video.frames[0]
        self.session.playback = Playback(
            # loop.time 使用单调时间（秒）；预留40毫秒，让下行音视频从共同的计划时刻开始
            starts=asyncio.get_running_loop().time() + 0.04,
            pcm=pcm,
            video=video,
            trace=trace,
            finished=finished,
        )
        trace.status = "playing"
        trace.mark("media.start")
        trace.mark("media.scheduled")

    # 实时流式回复链路：LLM 分句 → TTS 合成 → PCM 重采样并交给 Renderer → 等待播放
    async def stream_reply(self, text, trace):
        stream = self.session.reply_stream
        # reply 和 stream.reply 指向同一个 RenderedReply，生产者、渲染器与播放器共享本轮状态
        reply = stream.reply = RenderedReply(trace)
        held_video_frames = stream.held_video_frames
        # 有界 Queue 分别缓冲文本句子与 PCM 块；队列满时 await put 让快生产者等待慢消费者
        sentences = asyncio.Queue(maxsize=2)
        pcm = asyncio.Queue(maxsize=4)

        # 嵌套协程能读取外层变量；pcm.put 作为异步回调接收 TTS 的每一个音频块
        async def synthesize():
            await self.providers.tts.synthesize_sentences(sentences, trace, on_chunk_async=pcm.put)
            # None 表示该轮 TTS 已完成，允许下游处理完剩余 PCM 后退出
            await pcm.put(None)

        try:
            trace.mark("render.start")
            # TaskGroup 让四项工作并行；某一项失败时请求其他任务取消并等待全部清理
            async with asyncio.TaskGroup() as group:
                group.create_task(self.providers.llm.queue_reply_sentences(text, trace, sentences))
                group.create_task(synthesize())
                group.create_task(reply.enqueue(resample_reply(pcm, self.settings.tts_sample_rate)))
                group.create_task(stream.play_to_end(reply))
            # 集合推导式提取诊断事件名称；<= 检查所需的音视频首帧事件是否都出现
            sent = {event["stage"] for event in trace.events}
            if not {"media.audio_first_frame", "media.video_first_frame"} <= sent:
                # 说明：没有实际发送过音视频首帧，媒体发送器未激活
                raise ProviderError("media_sender_inactive")
            trace.mark("media.end", held_video_frames=stream.held_video_frames - held_video_frames)
        # 即使异常或被插话取消，也停止该轮对应的流式回复，清理旧缓冲
        finally:
            stream.stop_reply(reply)

    # 等待 Session 分段回调写入的 Future，shield 防止当前消费者取消时连带取消共享结果
    async def recognize(self):
        text = await asyncio.shield(self.turn.transcript)
        # 空文本代表分段没有有效终稿，记录无语音失败而不调用 LLM
        if not text:
            raise ProviderError("asr_no_speech")
        self.turn.trace.mark("asr.end", characters=len(text))
        return text

    # 普通播放的循环视频只在首次使用时加载，之后复用会话缓存
    async def prepare_demo_video(self, trace):
        self.stage = "render"
        trace.mark("render.start")
        if self.session.demo_video is None:
            self.session.demo_video = await self.providers.renderer.render(b"", trace)
        else:
            trace.mark("render.demo_video", cached=True)
        trace.mark("render.end", frames=len(self.session.demo_video.frames))

    async def synthesize_and_play(self, text, reply, trace, sentence_streaming):
        # bytearray 是可变字节缓冲，TTS 回调可持续追加，下行音频可边合成边读取
        pending = bytearray()

        # 把 TTS 接收中的 PCM 加入播放缓冲，允许尚未接收完就开始回传
        def receive_pcm(data):
            # 即使切轮后旧回调仍被调用，也通过对象身份判断避免污染新的播放状态
            if self.session.current_turn is not self.turn:
                return
            # 播放轨读取同一个缓冲区，后续 PCM 可以边合成边追加。
            pending.extend(data)
            # 非分句模式积累约120ms 音频再播放；分句模式收到首块即可启动
            enough_pcm = sentence_streaming or len(pending) >= self.settings.tts_sample_rate * 24 // 100
            if self.session.playback is None and enough_pcm:
                self.schedule(trace, self.session.demo_video, pending, finished=False)

        self.stage = "tts"
        # 分句流水线让 LLM 与 TTS 同时工作；普通模式直接合成完整回复
        if sentence_streaming:
            # 有界队列让 LLM 的切句速度跟随 TTS 的消费速度。
            sentences = asyncio.Queue(maxsize=2)
            try:
                async with asyncio.TaskGroup() as group:
                    llm = group.create_task(self.providers.llm.queue_reply_sentences(text, trace, sentences))
                    tts = group.create_task(
                        self.providers.tts.synthesize_sentences(sentences, trace, receive_pcm)
                    )
            # ExceptionGroup 可包含多个任务失败；先检查 LLM 再检查 TTS，定位实际失败阶段
            except ExceptionGroup:
                if not llm.cancelled() and llm.exception() is not None:
                    self.stage = "llm"
                    llm.result()
                if not tts.cancelled():
                    tts.result()
                raise
            # 分句模式 PCM 已逐步累计到 pending，普通模式取得 TTS 返回的完整字节串
            pcm = pending
        else:
            trace.mark("tts.start")
            pcm = await self.providers.tts.synthesize(reply, trace, receive_pcm)
            trace.mark("tts.end", bytes=len(pcm))
        # 若语音太短未达到提前播放条件，合成结束后统一启动；否则标记不会再追加数据
        if self.session.playback is None:
            self.schedule(trace, self.session.demo_video, pending)
        else:
            self.session.playback.finished = True

        return pcm

    # 完整视频渲染接口先得到全部 TTS 音频，再生成匹配的成品视频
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

    # 通过 PCM 字节数和采样率估算时长，等待媒体轨的结束事件并设置最长等待时间
    async def wait_for_playback(self, pcm, trace):
        self.stage = "media"
        audio_seconds = len(pcm) / (self.settings.tts_sample_rate * 2)
        await asyncio.wait_for(self.session.playback.audio_done.wait(), max(17, audio_seconds + 2))
        await asyncio.sleep(0.15)
        # 检查是否实际发送过媒体首帧；纯音频会话不要求视频首帧
        sent = {event["stage"] for event in trace.events}
        if "media.audio_first_frame" not in sent or (
            self.session.video_enabled and "media.video_first_frame" not in sent
        ):
            # 说明：没有实际发送过音视频首帧，媒体发送器未激活
            raise ProviderError("media_sender_inactive")
        trace.mark("media.end", underrun_frames=self.session.playback.underrun_frames)
        trace.status = "complete"

    # 单轮入口：等待旧轮退出 → 识别终稿 → 生成及播放 → 保存诊断
    async def process_turn(self, *, previous=None):
        """从识别到媒体回传运行一轮，并持久化最终诊断。"""
        turn = self.turn
        trace = turn.trace
        try:
            # 新轮已经可以接收 FunASR 结果，生成回复前等旧轮释放媒体资源。
            if previous is not None:
                await asyncio.gather(previous, return_exceptions=True)
            # 任务可能在等待旧轮时已关闭或被再次替换；此时按取消路径退出
            if self.session.closed or self.session.current_turn is not turn:
                raise asyncio.CancelledError
            turn.running = True
            # 150秒是单轮处理协程的超时，Turn 另有15秒识别等待定时器
            async with asyncio.timeout(150):
                trace.mark("media.rtp_start", streams=await self.session.connection.rtp_snapshot())

                text = await self.recognize()
                # 实时 Renderer 分支把 LLM、TTS、渲染和播放串成一条流水线
                if self.session.reply_stream is not None:
                    self.stage = "reply_stream"
                    await self.stream_reply(text, trace)
                    trace.status = "complete"
                    return

                # 视频完整渲染分支必须先取得整段回复；循环视频和纯音频可按配置分句合成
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
        # CancelledError 表示协程被取消，记录诊断后重新抛出以保留取消语义
        except asyncio.CancelledError:
            turn.end("cancelled")
            trace.status = "cancelled"
            trace.mark("cancelled", at=self.stage)
            raise
        # 普通异常记录实际业务错误或异常类型名称，服务端日志包含发生错误的具体阶段
        except Exception as error:
            turn.end("failed")
            trace.status = "failed"
            reason = str(error) if isinstance(error, ProviderError) else type(error).__name__
            trace.mark("failure", at=self.stage, error=reason)
            # 说明：轮次 %s 在 %s 阶段失败（%s 为原因）
            LOG.warning("Turn %s failed at %s (%s)", trace.identifier, self.stage, reason)
        # finally 无论何种退出都清空普通播放引用、记录 RTP 统计并保存本轮诊断
        finally:
            turn.running = False
            self.session.playback = None
            # 统计采集失败只记日志，仍继续保存此前已经取得的诊断内容
            try:
                trace.mark(
                    "media.rtp",
                    streams=await self.session.connection.rtp_snapshot(),
                    **self.session.connection.trace_fields(),
                )
            except Exception:
                # 说明：无法收集最终的 RTP 统计信息
                LOG.exception("Unable to collect final RTP statistics")
            await trace.save(self.settings.data_dir)
            self.session.last_saved_turn = trace.identifier
