# 回归测试：Opus 乱序、FEC/PLC 和解码生命周期
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
"""Production Opus receive path: reorder, FEC, PLC, timestamps and bounded gaps"""

import asyncio
import json
import os
import queue
import struct
import threading
import unittest
from array import array
from pathlib import Path

import av
from fractions import Fraction
from aiortc import AudioStreamTrack
from aiortc.jitterbuffer import JitterFrame
from aiortc.rtp import RtpPacket
from aiortc.rtcrtpparameters import RTCRtpCodecParameters

from studio.rtc.opus_receive import OpusFecDecoder, OpusReorderBuffer, decoder_worker
from test_media_resilience import decode, encode, mse, opus_library, speech_pcm

BASE_SEQUENCE = 65520
BASE_TIMESTAMP = 0xFFFF8000


def receive(packets, lost=(), order=None):
    buffer = OpusReorderBuffer({111})
    decoder = OpusFecDecoder()
    frames = []
    try:
        for index in (range(len(packets)) if order is None else order):
            if index in lost:
                continue
            packet = RtpPacket(payload_type=111, sequence_number=(BASE_SEQUENCE + index) & 65535,
                               timestamp=(BASE_TIMESTAMP + 960 * index) & 0xFFFFFFFF,
                               ssrc=12345, payload=packets[index])
            packet._data = packet.payload
            _, encoded = buffer.add(packet)
            if encoded:
                encoded.timestamp = (encoded.rtp_timestamp - BASE_TIMESTAMP) & 0xFFFFFFFF
                frames.extend(decoder.decode(encoded))
            assert len(buffer.pending) <= buffer.capacity
        for encoded in buffer.drain():
            encoded.timestamp = (encoded.rtp_timestamp - BASE_TIMESTAMP) & 0xFFFFFFFF
            frames.extend(decoder.decode(encoded))
        return frames, dict(decoder.stats)
    finally:
        decoder.close()


# 将解码音频帧展开为样本数组以比较内容和长度
def samples(frames):
    output = array("h")
    for frame in frames:
        output.frombytes(bytes(frame.planes[0])[:frame.samples * 4])
    return output


class UplinkFecTests(unittest.TestCase):
    # 预先准备本测试类共用的原生编解码资源
    @classmethod
    def setUpClass(cls):
        cls.packets = encode(speech_pcm(), True)
        cls.library = opus_library()

    # 验证生产接收路径在随机和突发丢包场景中的恢复
    def test_production_random_and_burst_recovery(self):
        import random

        packets = self.packets
        clean, _ = decode(self.library, packets, set(), False)
        scenarios = {str(percent) + "% random": {i for i in range(10, len(packets) - 1)
                     if random.Random(20261205 + i).random() < percent / 100}
                     for percent in (5, 10, 20)}
        for length in (2, 3):
            scenarios[str(length) + "-packet bursts"] = {
                i + delta for i in range(15, len(packets) - length, 25) for delta in range(length)}
        results = []
        for name, lost in scenarios.items():
            with self.subTest(name=name):
                frames, stats = receive(packets, lost)
                actual = samples(frames)
                plc, _ = decode(self.library, packets, lost, False)
                independent_fec, recovered = decode(self.library, packets, lost, True)
                self.assertEqual(actual, independent_fec)
                self.assertEqual(stats["fec_frames"], recovered)
                self.assertGreater(recovered, 0)
                self.assertEqual(stats["plc_samples"], (len(lost) - recovered) * 960)
                self.assertEqual(stats["decoded_packets"], len(packets) - len(lost))
                self.assertEqual([f.pts for f in frames], list(range(0, len(packets) * 960, 960)))
                self.assertTrue(all(f.sample_rate == 48000 and f.samples == 960 for f in frames))
                fec_mse, plc_mse = mse(clean, actual, lost), mse(clean, plc, lost)
                self.assertLess(fec_mse, plc_mse)
                results.append({"scenario": name, "lost": len(lost), **stats,
                                "mse_reduction_percent": round((1 - fec_mse / plc_mse) * 100, 2)})
        output = os.getenv("WEAKNET_OUTPUT")
        if output:
            (Path(output) / "uplink-fec-results.json").write_text(json.dumps(results, indent=2))
        print("UPLINK_PRODUCTION", json.dumps(results))

    # 验证没有带内冗余时使用 PLC，避免把隐藏帧误记为 FEC
    def test_no_fec_packets_use_plc(self):
        packets = encode(speech_pcm(), False)
        lost = {20, 40, 41}
        frames, stats = receive(packets, lost)
        reference, _ = decode(self.library, packets, lost, True)
        self.assertEqual(samples(frames), reference)
        self.assertEqual(stats["fec_frames"], 0)
        self.assertEqual(stats["plc_samples"], 3 * 960)

    # 验证乱序、重复与迟到包不会重复解码并破坏播放序列
    def test_reorder_duplicate_and_late_packets_are_not_double_decoded(self):
        packets = self.packets[:80]
        order = list(range(len(packets)))
        order[20], order[21] = order[21], order[20]
        order.insert(24, 20)
        frames, stats = receive(packets, order=order)
        clean, _ = decode(self.library, packets, set(), False)
        self.assertEqual(samples(frames), clean)
        self.assertEqual(stats["fec_frames"], 0)
        order = list(range(len(packets)))
        order.remove(20)
        order.insert(29, 20)
        frames, stats = receive(packets, order=order)
        self.assertEqual(len(frames), len(packets))
        self.assertEqual(len({f.pts for f in frames}), len(frames))
        self.assertGreater(stats["fec_frames"], 0)

    # 验证长缺口恢复有界，切换 SSRC 时重置旧状态
    def test_long_gap_is_bounded_and_source_change_resets(self):
        frames, stats = receive(self.packets[:80], set(range(20, 40)))
        self.assertGreater(stats["resets"], 0)
        self.assertLessEqual(len(frames), 66)
        self.assertTrue(all(b.pts > a.pts for a, b in zip(frames, frames[1:])))
        buffer = OpusReorderBuffer({111}, prefetch=1)
        decoder = OpusFecDecoder()
        try:
            for ssrc, sequence in ((1, 1), (2, 600)):
                packet = RtpPacket(payload_type=111, sequence_number=sequence,
                                   timestamp=sequence * 960, ssrc=ssrc, payload=self.packets[20])
                packet._data = packet.payload
                _, frame = buffer.add(packet)
                frame.timestamp = 0
                decoded = decoder.decode(frame)
                self.assertEqual(len(decoded), 1)
            self.assertEqual(decoder.stats["resets"], 1)
            _, late = buffer.add(packet.__class__(payload_type=111, sequence_number=2,
                                                  timestamp=1920, ssrc=1, payload=self.packets[21]))
            self.assertIsNone(late)
        finally:
            decoder.close()

    # 验证同一 SSRC 的序号重启不会使缓冲一直等待旧序列
    def test_same_source_sequence_restart_does_not_stall(self):
        buffer = OpusReorderBuffer({111}, prefetch=1)
        for sequence in (1000, 1001, 5, 6):
            packet = RtpPacket(payload_type=111, sequence_number=sequence,
                               timestamp=sequence * 960, ssrc=1, payload=self.packets[20])
            packet._data = packet.payload
            _, frame = buffer.add(packet)
            self.assertIsNotNone(frame)
            self.assertEqual(frame.sequence_number, sequence)

    # 验证连续序号的 DTX 时间戳跳跃不被当作丢包填补
    def test_dtx_timestamp_gap_is_not_recovered_as_packet_loss(self):
        buffer = OpusReorderBuffer({111}, prefetch=1)
        decoder = OpusFecDecoder()
        try:
            for index, timestamp in enumerate((0, 960, 960 * 20)):
                packet = RtpPacket(payload_type=111, sequence_number=index,
                                   timestamp=timestamp, ssrc=1, payload=self.packets[index])
                packet._data = packet.payload
                _, frame = buffer.add(packet)
                frame.timestamp = timestamp
                output = decoder.decode(frame)
                self.assertEqual(output[-1].pts, timestamp)
            self.assertEqual(decoder.stats["fec_frames"], 0)
            self.assertEqual(decoder.stats["plc_samples"], 0)
        finally:
            decoder.close()


class TransportUplinkTests(unittest.IsolatedAsyncioTestCase):
    # 通过实际 SRTP 接收链路验证恢复有效，同时保留网络丢包统计口径
    async def test_actual_srtp_receiver_recovers_and_preserves_network_loss_stats(self):
        import random
        from test_media_resilience import MediaNegotiationTests

        losses = {i for i in range(10, 80) if random.Random(20261205 + i).random() < 0.1}
        losses.update((30, 31, 60, 61, 62))
        pcm = speech_pcm()
        class InputSpeechTrack(AudioStreamTrack):
            async def recv(track):
                await super(InputSpeechTrack, track).recv()
                offset = getattr(track, "offset", 0)
                frame = av.AudioFrame(format="s16", layout="mono", samples=441)
                frame.sample_rate, frame.pts, frame.time_base = 22050, offset // 2, Fraction(1, 22050)
                frame.planes[0].update(pcm[offset:offset + 882].ljust(882, b"\0"))
                track.offset = offset + 882
                return frame
        client, server, _, _, _ = await MediaNegotiationTests.pair(
            self, uplink_fec=True, uplink_loss=losses, input_track=InputSpeechTrack())
        self.assertIn("useinbandfec=1", server.localDescription.sdp)
        receiver = server.getTransceivers()[0].receiver
        async with asyncio.timeout(5):
            while len(client._test_uplink_packets) < 90:
                await asyncio.sleep(0.02)
        await client.getSenders()[0].stop()
        decoded = []
        async with asyncio.timeout(5):
            while (frame := await receiver.track._queue.get()) is not None:
                decoded.append(frame)
        payloads = [p.payload for p in client._test_uplink_packets]
        lost = set(client._test_uplink_dropped)
        reference, recovered = decode(opus_library(), payloads, lost, True)
        self.assertEqual(samples(decoded), reference)
        self.assertGreater(recovered, 0)
        self.assertEqual(receiver._opus_fec_stats["fec_frames"], recovered)
        self.assertFalse(receiver._RTCRtpReceiver__decoder_thread)
        stats = await receiver.getStats()
        network_lost = sum(s.packetsLost for s in stats.values() if s.type == "inbound-rtp")
        self.assertEqual(network_lost, len(lost))
        result = {"sent_packets": len(payloads), "lost_packets": len(lost),
                  "fec_frames": recovered, "plc_samples": receiver._opus_fec_stats["plc_samples"],
                  "network_reported_loss": network_lost,
                  "decoded_matches_reference": True, "thread_stopped": True}
        if os.getenv("WEAKNET_OUTPUT"):
            (Path(os.environ["WEAKNET_OUTPUT"]) / "uplink-transport-results.json").write_text(
                json.dumps(result, indent=2))
        print("UPLINK_SRTP", json.dumps(result))


class DecoderLifecycleTests(unittest.IsolatedAsyncioTestCase):
    # 验证坏包不终止解码工作线程，停止时能回收线程
    async def test_invalid_packet_does_not_kill_worker_and_stop_is_joined(self):
        packets = encode(speech_pcm(), True)
        input_q, output_q = queue.Queue(), asyncio.Queue()
        stats, events = {}, []
        codec = RTCRtpCodecParameters(mimeType="audio/opus", clockRate=48000, channels=2, payloadType=111)
        worker = threading.Thread(target=decoder_worker, args=(
            asyncio.get_running_loop(), input_q, output_q,
            lambda event, **fields: events.append((event, fields)), stats))
        worker.start()
        for index, data in enumerate((packets[0], b"\xff", packets[2])):
            frame = JitterFrame(data=data, timestamp=index * 960)
            frame.sequence_number, frame.rtp_timestamp = index, index * 960
            frame.reset_decoder = index == 0
            input_q.put((codec, frame))
        input_q.put(None)
        decoded = []
        async with asyncio.timeout(3):
            while (frame := await output_q.get()) is not None:
                decoded.append(frame)
        await asyncio.to_thread(worker.join, 2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(decoded), 2)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(events[-1][0], "audio.decoder.summary")


if __name__ == "__main__":
    unittest.main()
