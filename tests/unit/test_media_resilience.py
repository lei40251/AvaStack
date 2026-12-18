# 回归测试：真实音视频协商、编码与反馈处理
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
"""Pinned Studio dependencies; optional FEC_SPEECH_PCM/WEAKNET_OUTPUT for speech evidence"""

import asyncio
import ctypes
import fractions
import json
import math
import os
import random
import struct
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace

import av
from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection, RTCRtpSender, RTCSessionDescription
from aiortc.codecs.opus import OpusEncoder
from aiortc.rtp import RtcpPacket, RtcpPsfbPacket, RtcpRtpfbPacket, RtpPacket, is_rtcp
from aiortc.sdp import SessionDescription

from studio.rtc.codec_policy import configure_audio_senders
from studio.rtc.opus_receive import configure_audio_receivers
from studio.rtc.video_resilience import configure_video_resilience
from studio.media import StudioTrack


# 加载并绑定测试使用的 libopus 函数，用于验证真实带内冗余
def opus_library():
    candidates = list(Path(av.__file__).parent.parent.glob("av.libs/*opus*"))
    if not candidates:
        raise RuntimeError("PyAV bundled libopus is required for packet-level FEC verification")
    library = ctypes.CDLL(str(candidates[0]))
    library.opus_packet_has_lbrr.argtypes = [ctypes.c_char_p, ctypes.c_int]
    library.opus_decoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    library.opus_decoder_create.restype = ctypes.c_void_p
    library.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                    ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
    library.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
    return library


# 生成可复现语音形状的 PCM 样本，供编码和恢复效果比较
def speech_pcm():
    source = os.getenv("FEC_SPEECH_PCM")
    if source:
        return Path(source).read_bytes()
    # Deterministic changing voiced signal keeps unit tests independent of TTS services
    samples = array("h", (int(5500 * math.sin(2 * math.pi * (160 + 35 * math.sin(i / 900)) * i / 22050)
                              + 1200 * math.sin(2 * math.pi * 1100 * i / 22050))
                           for i in range(22050 * 5)))
    return samples.tobytes()


# 把测试 PCM 编码为 Opus 包，按测试参数控制冗余生成
def encode(pcm, enabled):
    encoder = OpusEncoder()
    if enabled:
        encoder.codec.options = {"application": "voip", "fec": "1", "packet_loss": "10"}
    packets = []
    for offset in range(0, len(pcm) - 881, 882):
        frame = av.AudioFrame(format="s16", layout="mono", samples=441)
        frame.sample_rate = 22050
        frame.pts = offset // 2
        frame.time_base = fractions.Fraction(1, 22050)
        frame.planes[0].update(pcm[offset:offset + 882])
        payloads, _ = encoder.encode(frame)
        packets.extend(payloads)
    return packets


# 按测试丢包条件解码音频，并收集结果用于质量对比
def decode(library, packets, lost, fec):
    error = ctypes.c_int()
    decoder = library.opus_decoder_create(48000, 2, ctypes.byref(error))
    assert decoder and error.value == 0
    output = array("h")
    recovered = 0
    try:
        for index, packet in enumerate(packets):
            use_fec = index in lost and fec and index + 1 < len(packets) and index + 1 not in lost
            if use_fec:
                packet = packets[index + 1]
                recovered += library.opus_packet_has_lbrr(packet, len(packet)) == 1
            elif index in lost:
                packet = None
            samples = (ctypes.c_int16 * 1920)()
            size = library.opus_decode(decoder, packet, len(packet) if packet else 0,
                                       samples, 960, int(use_fec))
            assert size == 960, size
            output.extend(samples)
    finally:
        library.opus_decoder_destroy(decoder)
    return output, recovered


# 计算波形均方误差，量化恢复结果与参考音频的差异
def mse(reference, actual, lost):
    return sum((reference[index * 1920 + sample] - actual[index * 1920 + sample]) ** 2
               for index in lost for sample in range(1920)) / (len(lost) * 1920)


class OpusFecTests(unittest.TestCase):
    # 验证编码包确实包含 LBRR，且丢包时真实解码可恢复音频
    def test_actual_lbrr_and_packet_loss_recovery(self):
        library = opus_library()
        pcm = speech_pcm()
        disabled = encode(pcm, False)
        packets = encode(pcm, True)
        self.assertEqual(sum(library.opus_packet_has_lbrr(p, len(p)) for p in disabled), 0)
        lbrr = sum(library.opus_packet_has_lbrr(p, len(p)) for p in packets)
        self.assertGreater(lbrr, len(packets) // 2)
        clean, _ = decode(library, packets, set(), False)
        metrics = {"packets": len(packets), "lbrr_packets": lbrr, "scenarios": []}
        scenarios = {str(percent) + "% random": {i for i in range(10, len(packets) - 1)
                     if random.Random(20261205 + i).random() < percent / 100}
                     for percent in (5, 10, 20)}
        scenarios["two-packet bursts"] = {i + delta for i in range(15, len(packets) - 2, 25)
                                         for delta in (0, 1)}
        for name, lost in scenarios.items():
            plc, _ = decode(library, packets, lost, False)
            restored, recovered = decode(library, packets, lost, True)
            plc_mse = mse(clean, plc, lost)
            fec_mse = mse(clean, restored, lost)
            self.assertGreater(recovered, 0)
            self.assertNotEqual(restored, plc)
            # FEC should improve recovery over concealment for this reproducible fixture
            self.assertLess(fec_mse, plc_mse)
            metrics["scenarios"].append({"name": name, "lost": len(lost), "fec_recovered": recovered,
                                         "lost_frame_mse_plc": round(plc_mse, 2),
                                         "lost_frame_mse_fec": round(fec_mse, 2),
                                         "mse_reduction_percent": round((1 - fec_mse / plc_mse) * 100, 2)})
            destination = os.getenv("WEAKNET_OUTPUT")
            if destination and name == "10% random":
                root = Path(destination)
                root.mkdir(parents=True, exist_ok=True)
                for label, audio in (("no-loss", clean), ("10pct-plc", plc), ("10pct-fec", restored)):
                    with wave.open(str(root / (label + ".wav")), "wb") as file:
                        file.setnchannels(2)
                        file.setsampwidth(2)
                        file.setframerate(48000)
                        file.writeframes(audio.tobytes())
        if os.getenv("WEAKNET_OUTPUT"):
            (Path(os.environ["WEAKNET_OUTPUT"]) / "opus-loss-results.json").write_text(
                json.dumps(metrics, indent=2))
        print("OPUS_WEAKNET", json.dumps(metrics))


class SpeechTrack(AudioStreamTrack):
    def __init__(self):
        super().__init__()
        self.offset = 0

    async def recv(self):
        await super().recv()
        # The default AudioStreamTrack is 8 kHz; use a self-paced 48 kHz voice source
        start = self.offset
        data = array("h", (int(5000 * math.sin(2 * math.pi * 180 * (start + i) / 48000))
                           for i in range(960)))
        result = av.AudioFrame(format="s16", layout="mono", samples=960)
        result.sample_rate = 48000
        result.pts = self.offset
        result.time_base = fractions.Fraction(1, 48000)
        result.planes[0].update(data.tobytes())
        self.offset += 960
        return result


class MediaNegotiationTests(unittest.IsolatedAsyncioTestCase):
    # 建立真实测试 PeerConnection 对并收集媒体与反馈观测数据
    async def pair(self, codec="opus", fec=True, advertised=True, h264=False,
                   uplink_fec=False, uplink_loss=(), input_track=None, video_codec=None,
                   reorder_opus=False, diagnostics=None):
        video_codec = video_codec or ("H264" if h264 else None)
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        server = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        self.addAsyncCleanup(server.close)
        client.addTrack(input_track or SpeechTrack())
        audio = client.getTransceivers()[0]
        audio.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("audio").codecs
                                   if c.mimeType.lower() == "audio/" + codec.lower()])
        if video_codec:
            video = client.addTransceiver("video", direction="recvonly")
            video.setCodecPreferences([c for c in RTCRtpSender.getCapabilities("video").codecs
                                       if c.mimeType in ("video/" + video_codec, "video/rtx")])
        await client.setLocalDescription(await client.createOffer())
        offer = SessionDescription.parse(client.localDescription.sdp)
        for media in offer.media:
            for item in media.rtp.codecs:
                if item.mimeType.lower() == "audio/opus" and advertised:
                    item.parameters["useinbandfec"] = 1
        from aiortc.rtcrtpparameters import RTCRtcpFeedback
        for m in offer.media:
            if m.kind == "video":
                for c in m.rtp.codecs:
                    if c.mimeType != "video/rtx":
                        c.rtcpFeedback.append(RTCRtcpFeedback(type="ccm", parameter="fir"))
        offer_sdp = str(offer)
        await server.setRemoteDescription(RTCSessionDescription(offer_sdp, "offer"))
        server.addTrack(SpeechTrack())
        if video_codec:
            server.addTrack(StudioTrack(SimpleNamespace(playback=None, direct_stream=None, idle_video=None), "video"))
        settings = SimpleNamespace(opus_fec=fec, opus_packet_loss=10)
        configure_audio_senders(server, offer_sdp, settings, "test")
        configure_audio_receivers(server, settings, diagnostics, reorder_opus=reorder_opus)
        configure_video_resilience(server, offer_sdp)
        transport = server.getTransceivers()[0].sender.transport
        client_transport = client.getTransceivers()[0].receiver.transport
        h264_pts = {c.payloadType for media in offer.media if media.kind == "video"
                    for c in media.rtp.codecs if c.mimeType == "video/" + video_codec}
        sent, feedback, dropped = [], [], []
        original_send = transport._send_rtp
        original_client = client_transport._send_rtp

        async def send(data):
            if not is_rtcp(data):
                packet = RtpPacket.parse(data)
                sent.append(packet)
                # Drop a single H264 media packet; never drop retransmission packets
                if video_codec and packet.payload_type in h264_pts:
                    originals = [p for p in sent if p.payload_type == packet.payload_type]
                    if len(originals) == 12 and not dropped:
                        dropped.append(packet.sequence_number)
                        return
                if codec.lower() == "pcma" and packet.payload_type == 8:
                    if len([p for p in sent if p.payload_type == 8]) % 10 == 0:
                        return
            await original_send(data)

        client._test_uplink_packets = []
        client._test_uplink_dropped = []
        async def client_send(data):
            if is_rtcp(data):
                feedback.extend(RtcpPacket.parse(data))
            elif uplink_fec:
                packet = RtpPacket.parse(data)
                index = len(client._test_uplink_packets)
                client._test_uplink_packets.append(packet)
                if index in uplink_loss:
                    client._test_uplink_dropped.append(index)
                    return
            await original_client(data)

        transport._send_rtp = send
        client_transport._send_rtp = client_send
        await server.setLocalDescription(await server.createAnswer())
        if uplink_fec:
            configure_audio_senders(client, server.localDescription.sdp, settings, "test-uplink")
        await client.setRemoteDescription(server.localDescription)
        async with asyncio.timeout(5):
            while server.connectionState != "connected":
                await asyncio.sleep(0.01)
        return client, server, sent, feedback, dropped

    async def test_reordering_alone_does_not_report_fec(self):
        events = []
        diagnostics = SimpleNamespace(event=lambda name, **fields: events.append((name, fields)))
        _, server, *_ = await self.pair(fec=False, reorder_opus=True, diagnostics=diagnostics)
        receiver = server.getTransceivers()[0].receiver
        self.assertTrue(receiver._audio_recovery_buffer.opus_pts)
        configured = next(fields for name, fields in events if name == "audio.decoder.configured")
        self.assertFalse(configured["fec"])
        self.assertFalse(configured["opus_fec_available"])

    # 验证 Opus 策略按发送器隔离，并同时遵守对端能力和本地开关
    async def test_opus_policy_is_per_sender_and_respects_peer_and_switch(self):
        library = opus_library()
        for enabled, advertised in ((True, True), (False, True), (True, False)):
            client, server, sent, _, _ = await self.pair(fec=enabled, advertised=advertised)
            await asyncio.sleep(0.7)
            payloads = [p.payload for p in sent if p.payload_type != 0]
            self.assertTrue(payloads)
            lbrr = sum(library.opus_packet_has_lbrr(p, len(p)) for p in payloads)
            self.assertEqual(lbrr > 0, enabled and advertised)
            await client.close()
            await server.close()

    # 验证 VP8/H264 真实协商中的 FIR、重传与 REMB 反馈处理
    async def test_vp8_h264_fir_retransmission_and_remb(self):
        from aiortc.rtp import pack_remb_fci
        for codec in ("VP8","H264"):
            client,server,sent,feedback,dropped=await self.pair(video_codec=codec)
            await asyncio.sleep(0.8)
            video=next(t for t in server.getTransceivers() if t.kind=="video")
            self.assertTrue(dropped)
            self.assertTrue(any(isinstance(p,RtcpRtpfbPacket) and dropped[0] in p.lost for p in feedback))
            answer=SessionDescription.parse(server.localDescription.sdp)
            codecs=next(m for m in answer.media if m.kind=="video").rtp.codecs
            primary={c.payloadType for c in codecs if c.mimeType=="video/"+codec}
            rtx={c.payloadType for c in codecs if c.mimeType=="video/rtx"}
            self.assertTrue(any(p.payload_type in rtx and struct.unpack_from("!H",p.payload)[0]==dropped[0] for p in sent))
            self.assertTrue(any(f.type=="ccm" and f.parameter=="fir" for c in codecs for f in c.rtcpFeedback))
            requested=[]
            original=video.sender._send_keyframe
            def request():
                requested.append(True)
                original()
            video.sender._send_keyframe=request
            transport=client.getTransceivers()[0].sender.transport
            fir=RtcpPsfbPacket(fmt=4,ssrc=555,media_ssrc=0,fci=struct.pack("!IB3s",video.sender._ssrc,1,b"\0"*3))
            await transport._send_rtp(bytes(fir))
            async with asyncio.timeout(2):
                while not requested:await asyncio.sleep(0.01)
            await transport._send_rtp(bytes(fir))
            await asyncio.sleep(0.05)
            self.assertEqual(len(requested),1)
            await transport._send_rtp(bytes(RtcpPsfbPacket(fmt=15,ssrc=555,media_ssrc=0,
                fci=pack_remb_fci(600000,[video.sender._ssrc]))))
            async with asyncio.timeout(2):
                while video.sender._RTCRtpSender__encoder.target_bitrate!=600000:await asyncio.sleep(0.01)
            await client.close()
            await server.close()
        print("VP8/H264: NACK/RTX, standard FIR deduplication, REMB target bitrate verified")

    # 验证 PCMA/H264 组合的丢包、视频重传和关键帧反馈
    async def test_pcma_h264_loss_retransmission_and_keyframe(self):
        client, server, sent, feedback, dropped = await self.pair("pcma", h264=True)
        await asyncio.sleep(1.2)
        self.assertTrue(dropped, "H264 loss was not injected")
        self.assertTrue(any(isinstance(p, RtcpRtpfbPacket) and dropped[0] in p.lost for p in feedback))
        video = next(t for t in server.getTransceivers() if t.kind == "video")
        encoder = video.sender._RTCRtpSender__encoder
        self.assertEqual(type(encoder).__name__, "H264Encoder")
        audio = next(t for t in server.getTransceivers() if t.kind == "audio")
        self.assertEqual(type(audio.sender._RTCRtpSender__encoder).__name__, "PcmaEncoder")
        self.assertFalse(hasattr(audio.receiver, "_opus_fec_buffer"))
        self.assertTrue(hasattr(audio.receiver, "_audio_recovery_buffer"))
        pcma = [p for p in sent if p.payload_type == 8]
        self.assertTrue(pcma)
        self.assertTrue(all(len(p.payload) == 160 for p in pcma))
        answer = SessionDescription.parse(server.localDescription.sdp)
        video_media = next(m for m in answer.media if m.kind == "video")
        rtx_pts = {c.payloadType for c in video_media.rtp.codecs if c.mimeType == "video/rtx"}
        self.assertTrue(any(p.payload_type in rtx_pts and
                            struct.unpack_from("!H", p.payload)[0] == dropped[0] for p in sent))

        def idr(packet):
            payload = packet.payload
            kind = payload[0] & 31
            if kind == 5 or (kind == 28 and payload[1] & 31 == 5):
                return True
            offset = 1
            while kind == 24 and offset + 2 <= len(payload):
                size = struct.unpack_from("!H", payload, offset)[0]
                offset += 2
                if size and payload[offset] & 31 == 5:
                    return True
                offset += size
            return False

        primary = {c.payloadType for c in video_media.rtp.codecs if c.mimeType == "video/H264"}
        before = sum(idr(p) for p in sent if p.payload_type in primary)
        media_before = [p for p in sent if p.payload_type in primary]
        before_pts = (media_before[-1].timestamp - media_before[0].timestamp) & 0xFFFFFFFF
        receiver = next(t for t in client.getTransceivers() if t.kind == "video").receiver
        await receiver._send_rtcp_pli(video.sender._ssrc)
        async with asyncio.timeout(3):
            while sum(idr(p) for p in sent if p.payload_type in primary) <= before:
                await asyncio.sleep(0.02)
        self.assertTrue(any(isinstance(p, RtcpPsfbPacket) and p.fmt == 1 for p in feedback))
        async with asyncio.timeout(3):
            while (await receiver.track.recv()).pts <= before_pts:
                pass
        stats = await next(t for t in client.getTransceivers() if t.kind == "audio").receiver.getStats()
        reports = [s for s in stats.values() if s.type == "inbound-rtp"]
        self.assertTrue(any(s.packetsLost > 0 for s in reports))
        result = {
            "pcma_packets_attempted": len(pcma), "pcma_loss_percent": 10,
            "h264_dropped_seq": dropped, "nack_received": True, "rtx_original_seq_matched": True,
            "pli_triggered_idr": True, "decoded_video_after_pli": True,
            "audio_reported_loss": [s.packetsLost for s in reports]}
        if os.getenv("WEAKNET_OUTPUT"):
            (Path(os.environ["WEAKNET_OUTPUT"]) / "pcma-h264-results.json").write_text(
                json.dumps(result, indent=2))
        print("PCMA_H264_WEAKNET", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
