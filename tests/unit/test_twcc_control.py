"""固定时钟下的 TWCC 估算、限幅和恢复。"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from studio.rtc.twcc import TwccState, feedback_pack


class Encoder:
    def __init__(self):
        self.target_bitrate = 1000000

    @property
    def target_bitrate(self):
        return self.value

    @target_bitrate.setter
    def target_bitrate(self, value):
        self.value = min(3000000, max(500000, value))


class TwccControlTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.enterContext(patch("studio.rtc.twcc.time", SimpleNamespace(
            perf_counter=lambda: self.now, monotonic=lambda: self.now)))
        self.encoder = Encoder()
        self.senders = [SimpleNamespace(_RTCRtpSender__encoder=self.encoder)]
        self.events = []
        self.state = TwccState(lambda name, **fields: self.events.append(fields))
        self.counter = 0

    def send(self, *, size=1000, count=30, drop=(), primary=True, stretch=0):
        start = self.state.next_seq
        arrivals = {}
        for i in range(count):
            seq = self.state.sent_packet(size, primary_video=primary)
            if i not in drop:
                arrivals[seq] = self.now + 7 + i * stretch
            self.now += 0.01
        raw = feedback_pack(arrivals, start, self.state.next_seq, 1, self.counter)
        self.counter += 1
        self.state.consume(raw, self.senders)
        return raw

    def test_goodput_wrap_and_duplicate(self):
        self.state.next_seq = 65520
        self.now = 0.064 * (1 << 24) - 7.35
        raw = self.send()
        self.state.consume(raw, self.senders)
        self.assertEqual(self.state.loss_samples, 1)
        self.send()
        self.assertAlmostEqual(self.state.ack_rate, 800000, delta=1000)
        self.assertAlmostEqual(self.events[-1]["delay_trend_ms"], 0, delta=0.5)
        self.assertLessEqual(len(self.state.window), 61)

    def test_overlapping_feedback_corrects_missing_without_double_count(self):
        self.send(drop={7})
        overlap = feedback_pack({7: 107.07, 8: 107.08}, 7, 9, 1, 2)
        self.state.consume(overlap, self.senders)
        self.assertEqual(self.state.loss_samples, 1)
        self.assertEqual(len(self.state.window), 30)
        self.assertEqual(self.state._estimate()[1], 0)

    def test_congestion_recovery_starts_at_accepted_floor(self):
        for _ in range(7):
            self.send(drop=set(range(0, 30, 2)))
        self.assertEqual(self.state.target, 500000)
        self.assertEqual(self.encoder.target_bitrate, self.state.target)
        self.assertGreater(self.state.budget_until, self.now)
        self.send()
        self.assertEqual(self.state.target, 500000)
        for _ in range(18):
            self.send()
        self.assertGreaterEqual(self.state.target, 1000000)
        self.assertTrue(any(e["state"] == "recover" for e in self.events))
        self.assertLess(self.state.budget_until, self.now)

    def test_queue_growth_triggers_decrease_without_loss(self):
        for _ in range(4):
            self.send(stretch=0.003)
        self.assertTrue(any(e["state"] == "congested" for e in self.events))
        self.assertLess(self.encoder.target_bitrate, 1000000)

    def test_idle_and_non_video_feedback_do_not_ramp(self):
        for _ in range(8):
            self.send(size=100)
        self.assertEqual(self.state.target, 1000000)
        self.now += 4
        self.send(primary=False, drop=set(range(0, 30, 2)))
        self.assertEqual(self.encoder.target_bitrate, 1000000)
        self.assertEqual(self.state.ack_rate, 0)

    def test_truncated_unknown_and_stale_feedback(self):
        self.state.sent_packet(1200)
        raw = feedback_pack({0: 107}, 0, 1, 1, 0)
        with self.assertRaises(ValueError):
            self.state.consume(raw[:13], self.senders)
        self.assertIn(0, self.state.sent)
        self.now += 4
        self.state.consume(raw, self.senders)
        self.assertFalse(self.events)
        self.assertEqual(self.state.loss_samples, 0)
