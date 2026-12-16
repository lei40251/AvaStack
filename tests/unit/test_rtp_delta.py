"""用同一报告源复现音视频基线冲突，覆盖流切换和迟到包。"""

import unittest

from studio.diagnostics import Trace, rtp_delta


class RtpDeltaTests(unittest.TestCase):
    audio = dict(type="remote-inbound-rtp", kind="audio", ssrc=17)
    video = dict(type="remote-inbound-rtp", kind="video", ssrc=17)

    def test_shared_reporter_and_reversed_order(self):
        trace = Trace("session", "turn")
        trace.mark("media.rtp_start", streams=[
            dict(self.audio, packetsReceived=100, packetsLost=3),
            dict(self.video, packetsReceived=3320, packetsLost=1),
        ])
        self.assertNotIn("rtp_delta", trace.snapshot())
        trace.mark("media.rtp", streams=[
            dict(self.video, packetsReceived=6539, packetsLost=1),
            dict(self.audio, packetsReceived=675, packetsLost=2, jitter=40),
        ])
        for live in (True, False):
            self.assertEqual(trace.snapshot(live=live)["rtp_delta"], [
                dict(self.video, packetsReceived=3219, packetsLost=0),
                dict(self.audio, packetsReceived=575, packetsLost=-1),
            ])

    def test_new_ambiguous_and_reset_streams(self):
        a = dict(self.audio, packetsReceived=20, packetsLost=1)
        b = dict(a, packetsReceived=25, packetsLost=2)
        for start, end in (([], [b]), ([dict(a, ssrc=19)], [b]), ([dict(a, type="inbound-rtp")], [b]),
                           ([a, a], [b]), ([a], [b, b]), ([b], [a])):
            with self.subTest(start=start, end=end):
                self.assertEqual(rtp_delta(start, end), [self.audio] * len(end))

    def test_sender_and_partial_counters(self):
        sender = dict(self.audio, type="outbound-rtp")
        self.assertEqual(rtp_delta([dict(sender, packetsSent=50)], [dict(sender, packetsSent=4)]), [sender])
        self.assertEqual(rtp_delta([dict(sender, packetsSent=4)], [dict(sender, packetsSent=9, jitter=10)]),
                         [dict(sender, packetsSent=5)])
        self.assertEqual(rtp_delta([self.audio], [dict(self.audio, packetsReceived=10)]), [self.audio])
