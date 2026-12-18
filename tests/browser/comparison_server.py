# 浏览器弱网对比的固定媒体服务
# 使用可复现音源与视频编码策略，隔离回复内容变化对纠错效果对比的影响
"""Isolated browser comparison: real speech/video, 500 kbps video, no model calls"""
import asyncio
import os
import random
from fractions import Fraction
from pathlib import Path
import time
import wave
import av
from aiohttp import web
from aiortc import MediaStreamTrack
import aiortc.rtcrtpsender as senders
import studio.api.app as main
from studio.config import Settings
from studio.session import Session

ROOT = Path(__file__).resolve().parents[2]
BASELINE = os.getenv("RTP_BASELINE") == "1"
ADAPTIVE = os.getenv("RTP_ADAPTATION_TEST") == "1"


class Source(MediaStreamTrack):
    def __init__(self, kind):
        super().__init__()
        self.kind, self.number, self.started = kind,0,None
        if kind=="video":
            self.container=av.open(str(ROOT / "services/studio/assets/demo.mp4") if BASELINE else "/app/studio/assets/demo.mp4")
            self.frames=iter(self.container.decode(video=0))
            if ADAPTIVE:
                self.texture = random.Random(20261205).randbytes(640 * 400)
        elif BASELINE:
            with wave.open(str(ROOT / "tests/fixtures/smoke-input.wav")) as source:
                self.pcm = source.readframes(source.getnframes())
        else:
            self.pcm=Path("/evidence/speech.pcm").read_bytes()

    async def recv(self):
        if self.started is None:
            self.started = time.monotonic()
        step = 4500 if BASELINE else 3600
        interval = step / 90000 if self.kind == "video" else 0.02
        await asyncio.sleep(max(0,self.started+self.number*interval-time.monotonic()))
        if self.kind=="video":
            try:frame=next(self.frames)
            except StopIteration:
                self.container.seek(0)
                self.frames=iter(self.container.decode(video=0))
                frame=next(self.frames)
            if ADAPTIVE:
                # 固定片源纹理很少。移动纹理带让编码器有持续负载，不依赖外部素材。
                frame = frame.reformat(width=640, height=360, format="yuv420p")
                y = frame.planes[0]
                offset = (self.number * 11 % 360) * 640
                for line in range(40):
                    start = offset + line * 640
                    dest = line * y.line_size
                    memoryview(y)[dest:dest + 640] = self.texture[start:start + 640]
            frame.pts,frame.time_base=self.number*step,Fraction(1,90000)
        else:
            offset=(self.number*882)%((len(self.pcm)//882)*882)
            frame=av.AudioFrame(format="s16",layout="mono",samples=441)
            frame.sample_rate,frame.pts,frame.time_base=22050,self.number*441,Fraction(1,22050)
            frame.planes[0].update(self.pcm[offset:offset+882])
        self.number+=1
        return frame

    def stop(self):
        if self.readyState=="live" and self.kind=="video":
            self.container.close()
        super().stop()


factory=senders.get_encoder
class FixedVideo:
    def __init__(self, inner):
        self.inner=inner
        inner.target_bitrate=500000
    @property
    def target_bitrate(self):return self.inner.target_bitrate
    @target_bitrate.setter
    def target_bitrate(self,value):self.inner.target_bitrate=500000
    def __getattr__(self,key):return getattr(self.inner,key)

def encoder(codec):
    inner=factory(codec)
    return FixedVideo(inner) if codec.mimeType in ("video/VP8","video/H264") else inner

if not ADAPTIVE and os.getenv("FIXED_VIDEO_BITRATE", "1") == "1":
    senders.get_encoder=encoder
if os.getenv("FEC_ONLY") == "1":
    from studio.rtc.extended_media import ExtendedMedia
    original_install=ExtendedMedia.install_send
    def install(self):
        original_install(self)
        async def no_rtx(sequence):pass
        for ctx in self.contexts:
            if ctx.transceiver.kind=="video":
                ctx.sender._retransmit=no_rtx
    ExtendedMedia.install_send=install

main.StudioTrack=lambda session,kind,*args,**kwargs:Source(kind)
Session.process_input=lambda *args:None
if __name__ == "__main__":
    web.run_app(main.create_app(Settings.load()),host="0.0.0.0",port=Settings.load().port)
