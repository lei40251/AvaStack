# 回归测试：可复现弱网模拟与媒体隔离
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
import unittest
from types import SimpleNamespace
from aiortc.rtp import RtpPacket
from studio.rtc.uplink_loss import UplinkLoss, configure_uplink_loss
from test_media_resilience import encode, speech_pcm


class LossSimulationTests(unittest.IsolatedAsyncioTestCase):
    # 创建可记录已交付包的接收器替身，观测模拟丢包后的结果
    def receiver(self, mime="audio/opus"):
        received, events = [], []
        async def handle(packet, arrival_time_ms):
            received.append(packet.sequence_number)
        receiver = SimpleNamespace(_handle_rtp_packet=handle,
                                   _RTCRtpReceiver__stop_decoder=lambda: None)
        transceiver = SimpleNamespace(kind="audio", receiver=receiver,
            _codecs=[SimpleNamespace(mimeType=mime, payloadType=111)])
        pc = SimpleNamespace(getTransceivers=lambda: [transceiver])
        diagnostics = SimpleNamespace(event=lambda event, **fields: events.append((event, fields)))
        return receiver, pc, received, events, diagnostics

    # 验证关闭模拟时保持原路径，并检查未选中的媒体不会被丢弃
    async def test_off_is_identity_and_pcma_video_are_bypassed(self):
        receiver, pc, _, events, diagnostics = self.receiver()
        original = receiver._handle_rtp_packet
        configure_uplink_loss(pc, UplinkLoss(), diagnostics)
        self.assertIs(receiver._handle_rtp_packet, original)
        receiver, pc, _, _, diagnostics = self.receiver("audio/G722")
        original = receiver._handle_rtp_packet
        configure_uplink_loss(pc, UplinkLoss(mode="random"), diagnostics)
        self.assertIs(receiver._handle_rtp_packet, original)
        receiver, pc, _, _, diagnostics = self.receiver("video/H264")
        pc.getTransceivers()[0].kind = "video"
        original = receiver._handle_rtp_packet
        configure_uplink_loss(pc, UplinkLoss(mode="burst"), diagnostics)
        self.assertIs(receiver._handle_rtp_packet, original)

    # 验证随机和突发模拟在接收前丢包，并准确记录丢失序号
    async def test_random_and_burst_drop_before_receiver_and_log_exact_sequences(self):
        packet_data = encode(speech_pcm(), True)[25]
        for mode in ("random", "burst"):
            receiver, pc, received, events, diagnostics = self.receiver()
            configure_uplink_loss(pc, UplinkLoss(mode=mode, percent=20), diagnostics)
            for index in range(100):
                packet = RtpPacket(payload_type=111, sequence_number=index,
                                   timestamp=index * 960, ssrc=1, payload=packet_data)
                await receiver._handle_rtp_packet(packet, arrival_time_ms=index * 20)
            receiver._RTCRtpReceiver__stop_decoder()
            drops = [fields["sequence"] for event, fields in events if event == "audio.loss.injected"]
            self.assertEqual(set(received) | set(drops), set(range(100)))
            self.assertFalse(set(received) & set(drops))
            self.assertTrue(all(index >= 50 for index in drops))
            self.assertGreater(len(drops), 0)
            if mode == "burst":
                self.assertEqual(drops, [i for i in range(50,100) if (i-50)%10<2])
            self.assertEqual(events[-1][0], "audio.loss.summary")
            self.assertEqual(events[-1][1]["dropped_packets"], len(drops))

    # 验证 BUNDLE 中相同 PT 的音频不会被视频模拟误丢
    async def test_bundled_same_pt_audio_is_not_dropped_by_video_simulation(self):
        received=[]
        async def send(data):received.append(RtpPacket.parse(data).ssrc)
        async def stop():pass
        sender=SimpleNamespace(_ssrc=1,_rtx_ssrc=2,transport=SimpleNamespace(_send_rtp=send),stop=stop)
        transceiver=SimpleNamespace(kind="video",sender=sender,
            _codecs=[SimpleNamespace(mimeType="video/VP8",payloadType=111,parameters={})])
        pc=SimpleNamespace(getTransceivers=lambda:[transceiver])
        configure_uplink_loss(pc,UplinkLoss(mode="burst",percent=50,target="video"))
        for i in range(70):
            for ssrc in (1,99):
                await sender.transport._send_rtp(RtpPacket(payload_type=111,sequence_number=i,
                    timestamp=i*960,ssrc=ssrc,payload=b"test").serialize())
        self.assertEqual(received.count(99),70)
        self.assertEqual(sender._video_loss_stats["seen_packets"],70)
        self.assertGreater(sender._video_loss_stats["dropped_packets"],0)

    # 验证弱网参数只接受支持字段、类型与合法范围
    def test_validation(self):
        self.assertEqual(UplinkLoss.parse(None).mode, "off")
        for value in ("random", {"mode":"unknown"}, {"percent":True}, {"percent":51},
                      {"burst_length":0}, {"extra":1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                UplinkLoss.parse(value)


if __name__ == "__main__":
    unittest.main()
