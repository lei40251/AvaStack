"""联调测试共用的 WAV 麦克风输入轨道。"""

import asyncio
import wave
from fractions import Fraction

from aiortc import MediaStreamTrack
from av import AudioFrame


class Input(MediaStreamTrack):
    kind='audio'
    def __init__(self, path):
        super().__init__()
        with wave.open(str(path),'rb') as w:
            self.rate=w.getframerate()
            self.data=w.readframes(w.getnframes())
        self.next_start=self.rate
        self.step=self.rate//50
        self.pts=0
        self.start=None
    def repeat(self):
        self.next_start=self.pts+self.rate
    async def recv(self):
        clock=asyncio.get_running_loop()
        if self.start is None:self.start=clock.time()
        await asyncio.sleep(max(0,self.start+self.pts/self.rate-clock.time()))
        p=(self.pts-self.next_start)*2
        raw=(self.data[p:p+self.step*2] if p>=0 else b'').ljust(self.step*2,b'\0')
        frame=AudioFrame(format='s16',layout='mono',samples=self.step)
        frame.planes[0].update(raw.ljust(frame.planes[0].buffer_size,b'\0'))
        frame.sample_rate=self.rate
        frame.pts=self.pts
        frame.time_base=Fraction(1,self.rate)
        self.pts+=self.step
        return frame
