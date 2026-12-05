# 回归测试：PCMA 波形隐藏与连续时间戳
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
import unittest
from array import array
from types import SimpleNamespace
from aiortc.codecs.g711 import PcmaDecoder, PcmaEncoder
from aiortc.jitterbuffer import JitterFrame
from aiortc.rtp import RtpPacket
from studio.rtc.opus_receive import OpusReorderBuffer
from studio.rtc.pcma_receive import PcmaPlcDecoder
from test_media_resilience import speech_pcm
import av
from fractions import Fraction


class PcmaRecoveryTests(unittest.TestCase):
    # 验证 PCMA 用 PLC 填补后时间戳连续，且不增加 FEC 恢复计数
    def test_loss_concealed_with_continuous_timestamps_without_fec(self):
        encoder,packets=PcmaEncoder(),[]
        pcm=speech_pcm()
        for offset in range(0,len(pcm)-881,882):
            frame=av.AudioFrame(format="s16",layout="mono",samples=441)
            frame.sample_rate,frame.pts,frame.time_base=22050,offset//2,Fraction(1,22050)
            frame.planes[0].update(pcm[offset:offset+882])
            payloads,_=encoder.encode(frame)
            packets.extend(payloads)
        for missing in (set(),{20,21,40},{20,21,22}):
            buffer,stats=OpusReorderBuffer({8}),{}
            decoder=PcmaPlcDecoder(lambda *a,**k:None,stats)
            output=[]
            for i,data in enumerate(packets[:80]):
                if i in missing:continue
                packet=RtpPacket(payload_type=8,sequence_number=(65520+i)&65535,
                    timestamp=(0xFFFFF000+i*160)&0xffffffff,ssrc=1,payload=data)
                packet._data=data
                _,frame=buffer.add(packet)
                if frame:
                    frame.timestamp=(frame.rtp_timestamp-0xFFFFF000)&0xffffffff
                    output.extend(decoder.decode(frame))
            for frame in buffer.drain():
                frame.timestamp=(frame.rtp_timestamp-0xFFFFF000)&0xffffffff
                output.extend(decoder.decode(frame))
            self.assertEqual(len(output),80)
            self.assertEqual([f.pts for f in output],list(range(0,80*160,160)))
            self.assertEqual(stats["fec_frames"],0)
            self.assertEqual(stats["plc_samples"],len(missing)*160)
            if not missing:
                stock=PcmaDecoder()
                expected=b"".join(bytes(stock.decode(JitterFrame(p,i*160))[0].planes[0])[:320]
                                  for i,p in enumerate(packets[:80]))
                self.assertEqual(b"".join(bytes(f.planes[0]) for f in output),expected)


if __name__=="__main__":unittest.main()
