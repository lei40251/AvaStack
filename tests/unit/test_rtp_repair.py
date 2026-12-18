# 回归测试：RED、FEC、TWCC 线路格式与恢复边界
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
import struct
import time
import unittest
from types import SimpleNamespace
from aiortc.rtp import RtpPacket
from studio.rtc.rtp_repair import red_pack,red_unpack,fec_pack,FecCache
from studio.rtc.twcc import feedback_pack,feedback_unpack,TwccState


class RepairWireTests(unittest.TestCase):
    # 用已知字节向量验证 RED 编解包与长度边界
    def test_red_known_wire_and_bounds(self):
        wire=bytes.fromhex("ef0f00036f616263646566")
        self.assertEqual(red_pack(111,b"def",[(111,960,b"abc")]),wire)
        self.assertEqual(red_unpack(wire),(111,b"def",[(111,960,b"abc")]))
        for raw in (b"",b"\x80",b"\xef\x0f\x00\xff\x6fabc"):
            with self.assertRaises(ValueError):red_unpack(raw)

    # 验证 FEC 布局与已知向量，并检查恢复出的原包字节
    def test_fec_rfc_layout_vectors_and_recovery(self):
        first=bytes.fromhex("80600001000003c000000001010203")
        second=bytes.fromhex("80e00002000007800000000104050607")
        vectors={False:"008000010000044000070004c00005070507",
                 True:"008000070000044001000000000000010001e00005070507"}
        for flex,expected in vectors.items():
            wire=fec_pack([first,second],flex)
            self.assertEqual(wire,bytes.fromhex(expected))
            for good,missing in ((first,second),(second,first)):
                cache=FecCache()
                cache.add_media(1,struct.unpack_from("!H",good,2)[0],good)
                self.assertEqual(cache.add_fec(wire,1,flex),[missing])

    # 验证保护掩码跨序号回绕，双丢包需等待可解的其他方程
    def test_masks_wrap_and_two_losses_wait_for_other_equations(self):
        packets=[RtpPacket(payload_type=96,sequence_number=(65530+i)&65535,
            timestamp=i*3600,ssrc=1,payload=bytes([i])*20).serialize() for i in range(48)]
        for flex in (False,True):
            cache=FecCache()
            for i,p in enumerate(packets):
                if i!=47:cache.add_media(1,(65530+i)&65535,p)
            self.assertEqual(cache.add_fec(fec_pack(packets,flex),1,flex),[packets[47]])
            cache=FecCache()
            cache.add_media(1,65530,packets[0])
            self.assertEqual(cache.add_fec(fec_pack(packets[:3],flex),1,flex),[])
            repaired=cache.add_fec(fec_pack(packets[:2],flex),1,flex)
            self.assertEqual(set(repaired),set(packets[1:3]))

    # 验证为纠错拆包后仍能重建完整 VP8/H264 编码数据
    def test_repair_packetization_preserves_vp8_and_h264_data(self):
        from studio.rtc.repair_packetizer import split_vp8,split_h264
        from aiortc.codecs.vpx import VpxPayloadDescriptor
        source=bytes(range(256))*12
        descriptor=VpxPayloadDescriptor(partition_start=1,partition_id=0,picture_id=123)
        fragments=split_vp8(bytes(descriptor)+source,1100)
        self.assertTrue(all(len(p)<=1100 for p in fragments))
        parsed=[VpxPayloadDescriptor.parse(p) for p in fragments]
        self.assertEqual(b"".join(data for _,data in parsed),source)
        self.assertEqual([d.partition_start for d,_ in parsed],[1]+[0]*(len(parsed)-1))
        nal=b"\x65"+source
        fragments=split_h264(nal,1100)
        self.assertEqual(bytes([(fragments[0][0]&224)|(fragments[0][1]&31)])+b"".join(p[2:] for p in fragments),nal)
        self.assertTrue(fragments[0][1]&128 and fragments[-1][1]&64)
        existing=b"\x7c\xc5"+source
        fragments=split_h264(existing,1100)
        self.assertEqual(b"".join(p[2:] for p in fragments),source)

    # 验证 RED 在填充包和序号回绕存在时仍能推断真实音频序号
    def test_red_infers_real_audio_sequence_across_padding_and_wrap(self):
        from studio.rtc.rtp_repair import red_sequence
        self.assertEqual(red_sequence(103,1920,960,960,100,0,{101}),102)
        self.assertEqual(red_sequence(1,1920,960,960,65534,0,{65535}),0)
        self.assertIsNone(red_sequence(104,1920,960,960,100,0,{101}))
        self.assertIsNone(red_sequence(103,1920,960,0,100,0,set()))

    # 验证交错校验提供独立方程以恢复连续两个丢包
    def test_interleaved_parity_recovers_two_consecutive_losses(self):
        packets=[RtpPacket(payload_type=96,sequence_number=i,timestamp=i*3600,ssrc=1,payload=bytes([i])*40).serialize() for i in range(4)]
        for flex in (False,True):
            cache=FecCache()
            for i in (0,3):cache.add_media(1,i,packets[i])
            recovered=cache.add_fec(fec_pack(packets[::2],flex),1,flex)
            recovered+=cache.add_fec(fec_pack(packets[1::2],flex),1,flex)
            self.assertEqual(set(recovered),{packets[1],packets[2]})

    # 验证 TWCC 目标码率确实应用到实际视频编码器
    def test_twcc_target_is_applied_by_real_video_encoders(self):
        import av
        from fractions import Fraction
        from aiortc.codecs import get_encoder
        from aiortc.rtcrtpparameters import RTCRtpCodecParameters
        for name in ("VP8","H264"):
            encoder=get_encoder(RTCRtpCodecParameters(mimeType="video/"+name,clockRate=90000,payloadType=96))
            encoder.target_bitrate=1000000
            def frame(pts):
                f=av.VideoFrame(160,120,"yuv420p")
                for plane in f.planes:plane.update(bytes([64])*plane.buffer_size)
                f.pts,f.time_base=pts,Fraction(1,90000)
                return f
            encoder.encode(frame(0))
            self.assertEqual(encoder.codec.bit_rate,1000000)
            state=TwccState(lambda *a,**k:None)
            for i in range(10):state.sent[i]=(time.monotonic()+i*.02,1200)
            state.consume(feedback_pack({i:.064+i*.02 for i in (0,1,4,7)},0,10,1,0),
                          [SimpleNamespace(_RTCRtpSender__encoder=encoder)])
            encoder.encode(frame(3600))
            self.assertEqual(encoder.codec.bit_rate,850000)

    # 用已知反馈向量验证 TWCC 回绕、丢包与乱序解析
    def test_twcc_known_vector_wrap_loss_and_reordering(self):
        arrivals={65534:.065,0:.0675}
        expected=bytes.fromhex("8fcd00050000000100000000fffe000300000100d100040a")
        self.assertEqual(feedback_pack(arrivals,65534,1,1,0),expected)
        result=feedback_unpack(expected)
        self.assertEqual([s for s,_ in result],[65534,65535,0])
        self.assertIsNone(result[1][1])
        self.assertAlmostEqual(result[0][1],.065)
        self.assertAlmostEqual(result[2][1],.0675)
        reordered=feedback_pack({4:.065,5:.0645},4,6,1,1)
        self.assertLess(feedback_unpack(reordered)[1][1],feedback_unpack(reordered)[0][1])

    # 验证 TWCC 反馈改变实际编码器参数，重复反馈不重复生效
    def test_twcc_feedback_changes_actual_encoder_and_deduplicates(self):
        events=[]
        state=TwccState(lambda name,**fields:events.append((name,fields)))
        for i in range(10):state.sent[i]=(time.monotonic()+i*.02,1200)
        encoder=SimpleNamespace(target_bitrate=1000000)
        sender=SimpleNamespace(_RTCRtpSender__encoder=encoder)
        wire=feedback_pack({i:.064+i*.02 for i in (0,1,4,7)},0,10,1,0)
        state.consume(wire,[sender])
        self.assertEqual(encoder.target_bitrate,850000)
        state.consume(wire,[sender])
        self.assertEqual(len(events),1)
        self.assertEqual(state.loss_samples, 1)

class RepairFrameBoundaryTests(unittest.IsolatedAsyncioTestCase):
    # 验证带内 FEC 只插在完整视频帧之后，不拆开帧内媒体序号
    async def test_inband_fec_never_splits_a_video_frame(self):
        from collections import OrderedDict
        from aiortc.rtp import HeaderExtensionsMap
        from studio.rtc.extended_media import ExtendedMedia
        from studio.rtc.video_send import VideoSendPolicy
        mapping=HeaderExtensionsMap()
        sender=SimpleNamespace(_ssrc=1,_RTCRtpSender__octet_count=0,_RTCRtpSender__packet_count=0)
        ctx=SimpleNamespace(sender=sender,primary=SimpleNamespace(payloadType=96),
            red=SimpleNamespace(payloadType=122),ulp=SimpleNamespace(payloadType=124),flex=None,
            transceiver=SimpleNamespace(kind="video"),video=VideoSendPolicy(False),twcc=False,offset=0,group=[],peer_loss=.2,map=mapping,
            history=OrderedDict(),stats=dict(red_sent=0,fec_sent=0),previous_audio=None,
            packet_bytes=lambda packet,zero=False:packet.serialize(mapping))
        media=ExtendedMedia.__new__(ExtendedMedia)
        media.states={}
        packets=[]
        async def wire(raw):packets.append(RtpPacket.parse(raw))
        for i in range(5):
            await media.send_rtp(None,ctx,RtpPacket(payload_type=96,sequence_number=100+i,
                timestamp=3600,ssrc=1,marker=int(i==4),payload=b"frame"),wire)
            if i<4:self.assertEqual(len(packets),i+1)
        self.assertEqual([p.sequence_number for p in packets[:5]],list(range(100,105)))
        self.assertTrue(all(p.payload[0]==96 for p in packets[:5]))
        self.assertTrue(all(p.payload[0]==124 for p in packets[5:]))
        self.assertEqual(ctx.stats["fec_sent"],3)


if __name__=="__main__":unittest.main()
