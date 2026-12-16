import unittest
from array import array
from audioop import add, mul, rms
from random import Random

from studio.media.echo import PlaybackEcho, RATE, SEARCH_SAMPLES


class PlaybackEchoTests(unittest.TestCase):
    def setUp(self):
        random = Random(14)
        self.samples = 320
        self.reference = array("h", (random.randint(-6000, 6000) for _ in range(RATE + 8 * self.samples)))
        self.echo = PlaybackEcho()
        self.user = array("h", (random.randint(-1300, 1300) for _ in range(self.samples))).tobytes()
        self.echo.remember(self.reference[:RATE].tobytes(), RATE)

    def returned(self, index):
        start = RATE - self.samples - 2637 + index * self.samples
        direct = mul(self.reference[start:start + self.samples].tobytes(), 2, 0.5)
        reflected = mul(self.reference[start - 97:start - 97 + self.samples].tobytes(), 2, 0.15)
        return add(direct, reflected, 2)

    def advance(self, index):
        start = RATE + index * self.samples
        self.echo.remember(self.reference[start:start + self.samples].tobytes(), RATE)

    def learn(self):
        for index in range(5):
            cleaned = self.echo.filter(self.returned(index))
            self.advance(index)
        return cleaned

    def test_removes_delayed_echo_and_room_reflection(self):
        self.assertLess(rms(self.learn(), 2), 100)
        self.assertEqual(self.echo.suppressed_frames, 3)

    def test_overlapping_voice_keeps_its_onset(self):
        self.learn()
        cleaned = self.echo.filter(add(self.returned(5), self.user, 2))
        error = add(cleaned, mul(self.user, 2, -1), 2)
        self.assertLess(rms(error, 2), rms(self.user, 2) // 2)
        self.assertGreater(rms(cleaned[:160], 2), rms(self.user[:160], 2) * 0.8)

    def test_unmatched_user_and_post_playback_speech_pass(self):
        self.learn()
        self.assertEqual(self.echo.filter(self.user), self.user)
        self.echo.remember(bytes(2 * SEARCH_SAMPLES), RATE)
        returned = self.returned(6)
        self.assertEqual(self.echo.filter(returned), returned)
        self.assertEqual(self.echo.suppressed_frames, 3)
