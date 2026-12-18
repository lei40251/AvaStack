"""用可控时间验证视频分片、重传预算和基于反馈的 FEC 切换。"""

import asyncio
import struct
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import patch

from aiortc.rtp import HeaderExtensionsMap, RtpPacket
from studio.rtc.extended_media import ExtendedMedia
from studio.rtc.video_send import VideoSendPolicy


class VideoSendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 10.0
        self.enterContext(patch("studio.rtc.video_send.perf_counter", lambda: self.now))
        self.policy = VideoSendPolicy(True)

    async def test_pacing_is_bounded_and_does_not_accumulate_between_frames(self):
        async def sleep(deadline, delay):
            self.now += delay

        with patch("studio.rtc.video_send._wait", sleep):
            for count in (1, 4, 100):
                start = self.now
                self.policy.start_frame([bytes(1000)] * count, 500000)
                times = []
                for _ in range(count):
                    await self.policy.pace(1032)
                    times.append(self.now)
                self.assertEqual(times[0], start)
                self.assertLessEqual(times[-1] - start, 0.01501)
                if count > 1:
                    self.assertGreater(times[-1] - start, 0.010)
            self.now += 0.1
            end = self.now
            await self.policy.pace(1032)
            self.assertEqual(self.now, end)

    async def test_cancellation_never_leaves_a_background_send(self):
        self.policy.start_frame([bytes(1200)] * 2, 500000)
        await self.policy.pace(1200)
        with patch("studio.rtc.video_send._wait", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.policy.pace(1200)
        self.assertFalse(self.policy.stats["paced_packets"])

    def test_loss_hysteresis_and_feedback_timeout(self):
        policy = self.policy
        self.assertEqual(policy.parity_rows(0), 1)
        policy.feedback(0)
        self.assertEqual(policy.parity_rows(0), 0)
        policy.feedback(0.1)
        policy.feedback(0)
        self.assertEqual(policy.parity_rows(0), 2)
        self.now += 0.8
        self.assertEqual(policy.parity_rows(0), 1)
        self.now += 0.8
        self.assertEqual(policy.parity_rows(0), 0)
        self.now += 2
        self.assertEqual(policy.parity_rows(0), 1)
        forced = VideoSendPolicy(False)
        self.assertEqual(forced.parity_rows(0), 1)
        self.assertEqual(forced.parity_rows(0.1), 2)

    def test_encode_budget_is_temporary_and_never_skips_three_frames(self):
        policy = self.policy
        policy.feedback(0.2)
        policy.budget = 200000
        policy.budget_until = self.now + 1.25
        self.assertEqual(policy.parity_rows(0.2), 1)
        policy.start_frame([bytes(6000)], 500000)
        self.assertTrue(policy.skip_frame())
        self.now += 0.04
        self.assertTrue(policy.skip_frame())
        self.now += 0.04
        self.assertFalse(policy.skip_frame())
        self.now += 1.3
        self.assertFalse(policy.skip_frame())
        policy.start_frame([bytes(6000)], 500000)
        self.assertFalse(policy.skip_frame())
        self.assertEqual(policy.stats["skipped_before_encode"], 2)

    def test_small_frames_within_budget_keep_full_cadence(self):
        self.policy.budget = 500000
        self.policy.budget_until = self.now + 1.25
        for _ in range(20):
            self.policy.start_frame([bytes(800)], 500000)
            self.assertFalse(self.policy.skip_frame())
            self.now += 0.05

    def test_rtt_cooldown_retry_limit_and_expiry(self):
        policy = self.policy
        policy.remember(65535)
        policy.remember(0)
        self.assertTrue(policy.allow_retry(65535, 100, 0.08))
        self.now += 0.05
        self.assertFalse(policy.allow_retry(65535, 100, 0.08))
        self.assertTrue(policy.allow_retry(0, 100, None))
        for allowed in (True, True, True, False):
            self.now += 0.09
            self.assertEqual(policy.allow_retry(65535, 100, 0.08), allowed)
        self.now += 0.2
        self.assertFalse(policy.allow_retry(0, 100, None))
        self.assertFalse(policy.allow_retry(123, 100, None))

    def test_abandoned_reference_requests_bounded_keyframes(self):
        requests = []
        policy = VideoSendPolicy(True, lambda: requests.append(self.now))
        policy.remember(1)
        policy.remember(2, media=False)
        self.now += 0.6
        for seq in (2, 3):
            self.assertFalse(policy.allow_retry(seq, 100, None))
        self.assertFalse(requests)
        self.assertFalse(policy.allow_retry(1, 100, None))
        self.now += 0.01
        policy.remember(4)
        self.now += 0.6
        self.assertFalse(policy.allow_retry(4, 100, None))
        self.now += 0.5
        self.assertFalse(policy.allow_retry(1, 100, None))
        self.assertEqual(len(requests), 1)
        self.assertFalse(policy.allow_retry(4, 100, None))
        self.assertEqual(len(requests), 2)

    def test_retry_budget_recovers_and_is_per_sender(self):
        for sequence in range(300):
            self.policy.remember(sequence)
        self.assertEqual(len(self.policy.history), 256)
        self.assertFalse(self.policy.allow_retry(0, 1000, None))
        for sequence in range(60, 66):
            self.assertTrue(self.policy.allow_retry(sequence, 1200, None))
        self.assertFalse(self.policy.allow_retry(66, 1200, None))
        other = VideoSendPolicy(True)
        other.remember(66)
        self.assertTrue(other.allow_retry(66, 1200, None))
        self.now += 0.05
        self.assertTrue(self.policy.allow_retry(66, 1200, None))

    async def test_rtx_uses_original_sequence_even_without_fec(self):
        packets = []
        async def wire(data):
            packets.append(RtpPacket.parse(data))

        class Channel:
            _rtp_header_extensions_map = HeaderExtensionsMap()

        channel = Channel()
        channel._send_rtp = wire
        sender = SimpleNamespace(_ssrc=1, _rtx_ssrc=2, _RTCRtpSender__rtx_sequence_number=65535,
                                 _RTCRtpSender__rtt=None, _RTCRtpSender__octet_count=0)
        codec = SimpleNamespace(mimeType="video/rtx", payloadType=97, parameters={"apt": 96})
        ctx = SimpleNamespace(transceiver=SimpleNamespace(kind="video", _codecs=[codec]), sender=sender,
                              primary=SimpleNamespace(payloadType=96), video=self.policy, twcc=False,
                              red=None, flex=None, ulp=None, offset=0, history=OrderedDict(), map=HeaderExtensionsMap())
        media = ExtendedMedia.__new__(ExtendedMedia)
        media.states = {}
        media.by_transport = {channel: [ctx]}
        media.install_send()
        original = RtpPacket(payload_type=96, sequence_number=23, timestamp=456, ssrc=1, payload=b"abc")
        await channel._send_rtp(original.serialize())
        await sender._retransmit(23)
        await sender._retransmit(23)
        self.assertEqual(len(packets), 2)
        self.assertEqual((packets[1].ssrc, packets[1].payload_type, packets[1].timestamp), (2, 97, 456))
        self.assertEqual(packets[1].payload, struct.pack("!H", 23) + b"abc")
        self.assertEqual(sender._RTCRtpSender__rtx_sequence_number, 0)
        self.assertEqual(self.policy.stats["retry_duplicate"], 1)
