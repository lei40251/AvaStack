"""上行音频采集、直驱与持续识别。"""

import asyncio
import logging

from aiortc.mediastreams import MediaStreamError
from av import AudioResampler

from ..providers.errors import ProviderError
from .turn import BUFFERED_FRAMES

LOG = logging.getLogger(__name__)


class AudioInput:
    """每条连接独享一个重采样器和一条可选的会话级 ASR 队列。"""

    def __init__(self, streaming_asr):
        self.resampler = AudioResampler(format="s16", layout="mono", rate=16000)
        self.asr_audio_queue = asyncio.Queue(maxsize=BUFFERED_FRAMES + 1) if streaming_asr else None
        self.asr_input_ended = False

    # 持续读取浏览器音频帧，重采样后交给输入处理流程
    async def receive(self, session, track):
        if session.direct_stream is not None:
            await self.receive_direct(session, track)
            return
        try:
            while True:
                frame = await track.recv()
                if not session.auto_mode and not (session.current_turn and session.current_turn.recording):
                    continue
                for output in self.resampler.resample(frame):
                    data = bytes(output.planes[0])[: output.samples * 2]
                    if session.streaming_asr:
                        if not data:
                            continue
                        if self.asr_audio_queue.qsize() >= BUFFERED_FRAMES:
                            raise ProviderError("asr_backpressure")
                        self.asr_audio_queue.put_nowait(session.echo.filter(data))
                    elif session.auto_mode:
                        session.process_input(data, frame.sample_rate)
                    elif session.current_turn and session.current_turn.recording:
                        session.current_turn.push(data, frame.sample_rate)
        except MediaStreamError:
            if session.current_turn is not None:
                session.current_turn.end("track_closed")
        except (ValueError, RuntimeError):
            if session.current_turn is not None:
                session.current_turn.overloaded = True
                session.current_turn.end("capture_failed")
        finally:
            session.capture_ended = True
            self.end_asr_input()

    async def receive_direct(self, session, track):
        session.direct_stream.state = "connecting"
        try:
            await session.direct_stream.run(
                session.providers.http, session.settings.direct_render_url, track, self.resampler
            )
        except MediaStreamError:
            pass
        except Exception as error:
            session.direct_stream.state = "failed"
            LOG.warning("Direct Renderer stream for session %s ended: %s", session.id, error)
        finally:
            LOG.info(
                "Direct session %s ended: pairs=%d held=%d longest_hold=%d idle_input=%d",
                session.id,
                session.direct_stream.received,
                session.direct_stream.held_video_frames,
                session.direct_stream.longest_video_hold,
                session.direct_stream.idle_input_pairs,
            )
            session.direct_stream.pairs.clear()
            session.capture_ended = True
            if session.direct_stream.state != "failed":
                session.direct_stream.state = "closed"

    def end_asr_input(self):
        if self.asr_audio_queue is not None and not self.asr_input_ended:
            self.asr_input_ended = True
            self.asr_audio_queue.put_nowait(None)

    async def stream_input(self, session):
        try:
            await session.providers.asr.stream_recognize(
                self.asr_audio_queue, session.id, session.on_asr_segment
            )
        except Exception as error:
            LOG.warning("FunASR stream for session %s ended: %s", session.id, type(error).__name__)
            session.capture_ended = True
            if session.asr_turn and session.asr_turn.recording:
                session.asr_turn.end("asr_stream_closed")
            if session.audio_capture_task and not session.audio_capture_task.done():
                session.audio_capture_task.cancel()
