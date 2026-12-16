"""上行音频采集、直驱与持续识别。"""

import asyncio
import logging
from aiortc.mediastreams import MediaStreamError

from ..providers.client import ProviderError
from .turn import BUFFERED_FRAMES


LOG = logging.getLogger(__package__ + ".session")


class AudioInputMixin:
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
