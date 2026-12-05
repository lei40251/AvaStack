# 浏览器弱网对比的固定媒体服务
# 使用可复现音源与视频编码策略，隔离回复内容变化对纠错效果对比的影响
"""Isolated browser comparison: real speech/video, 500 kbps video, no model calls"""
import asyncio
import os
from fractions import Fraction
from pathlib import Path
import time
import av
from aiohttp import web
from aiortc import MediaStreamTrack
import aiortc.rtcrtpsender as senders
import studio.__main__ as main
from studio.config import Settings
from studio.session import Session


class Source(MediaStreamTrack):
    def __init__(self, kind):
        super().__init__()
        self.kind, self.number, self.started = kind,0,time.monotonic()
        if kind=="video":
            self.container=av.open("/app/studio/assets/demo.mp4")
            self.frames=iter(self.container.decode(video=0))
        else:
            self.pcm=Path("/evidence/speech.pcm").read_bytes()

    async def recv(self):
        await asyncio.sleep(max(0,self.started+self.number*(0.04 if self.kind=="video" else 0.02)-time.monotonic()))
        if self.kind=="video":
            try:frame=next(self.frames)
            except StopIteration:
                self.container.seek(0)
                self.frames=iter(self.container.decode(video=0))
                frame=next(self.frames)
            frame.pts,frame.time_base=self.number*3600,Fraction(1,90000)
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

if os.getenv("FIXED_VIDEO_BITRATE", "1") == "1":
    senders.get_encoder=encoder
if os.getenv("FEC_ONLY") == "1":
    from studio.rtc.extended_media import ExtendedMedia
    original_install=ExtendedMedia.install_send
    def install(self):
        original_install(self)
        async def no_rtx(sequence):pass
        for ctx in self.contexts:
            if ctx.t.kind=="video":
                ctx.sender._retransmit=no_rtx
    ExtendedMedia.install_send=install

main.StudioTrack=lambda session,kind,*args:Source(kind)
Session.process_input=lambda *args:None
web.run_app(main.create_app(Settings.load()),host="0.0.0.0",port=Settings.load().port)
