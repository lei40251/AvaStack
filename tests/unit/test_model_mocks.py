from __future__ import annotations

import struct
import unittest

from asr_service import AsrAudioFrame, AsrEventType, AsrScenario, ScriptedASR
from llm_service import LlmEventType, LlmScenario, ScriptedLLM
from tts_service import AudioFormat as TtsAudioFormat
from tts_service import SynthesisRequest, ToneTTS, TtsScenario
from voice_conversion_service import (
    ScriptedVoiceConversion,
    VoiceConversionAudioFrame,
    VoiceConversionScenario,
)

ASR_PCM = b"\x00" * 640
VC_PCM = struct.pack("<320h", *([1000] * 320))


def _assert_error_code(test: unittest.TestCase, error: BaseException, expected: str) -> None:
    actual = getattr(getattr(error, "code", None), "value", getattr(error, "code", None))
    test.assertEqual(actual, expected)


class ModelMockTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_normal_boundaries_partials_and_single_final(self) -> None:
        model = ScriptedASR(AsrScenario(partials=("你", "你好"), final="你好", boundary_delay_ms=0))
        frames = [
            AsrAudioFrame(ASR_PCM, sequence=1, media_timestamp_samples=0),
            AsrAudioFrame(ASR_PCM, sequence=2, media_timestamp_samples=320),
        ]

        events = [event async for event in model.recognize(frames, stream_id="asr-1")]

        self.assertEqual(
            [event.event_type for event in events],
            [
                AsrEventType.SPEECH_START,
                AsrEventType.PARTIAL,
                AsrEventType.PARTIAL,
                AsrEventType.FINAL,
                AsrEventType.SPEECH_END,
            ],
        )
        self.assertEqual([event.revision for event in events], [1, 2, 3, 4, 5])
        self.assertEqual(sum(event.is_final for event in events), 1)
        self.assertEqual(sum(event.event_type is AsrEventType.SPEECH_START for event in events), 1)
        self.assertEqual(sum(event.event_type is AsrEventType.SPEECH_END for event in events), 1)

    async def test_asr_rejects_non_20ms_input_and_non_contiguous_sequence(self) -> None:
        model = ScriptedASR()
        with self.assertRaises(Exception) as format_error:
            await anext(model.recognize([b"\x00" * 639], stream_id="bad-format"))
        _assert_error_code(self, format_error.exception, "INVALID_ARGUMENT")

        frames = [
            AsrAudioFrame(ASR_PCM, sequence=1),
            AsrAudioFrame(ASR_PCM, sequence=3),
        ]
        with self.assertRaises(Exception) as sequence_error:
            [event async for event in model.recognize(frames, stream_id="bad-sequence")]
        _assert_error_code(self, sequence_error.exception, "INVALID_ARGUMENT")

    async def test_asr_cancel_suppresses_delayed_final_and_boundary(self) -> None:
        model = ScriptedASR(AsrScenario(final_delay_ms=100))
        stream = model.recognize([AsrAudioFrame(ASR_PCM)], stream_id="asr-cancel")
        first = await anext(stream)
        self.assertEqual(first.event_type, AsrEventType.SPEECH_START)
        await model.cancel("asr-cancel")
        self.assertEqual([event async for event in stream], [])

    async def test_llm_sequence_and_unique_finish(self) -> None:
        model = ScriptedLLM(LlmScenario(deltas=("a", "b", "c"), include_usage=True))
        events = [
            event async for event in model.generate("generation-1", generation_id="generation-1")
        ]

        self.assertEqual([event.sequence for event in events], [1, 2, 3, 4, 5])
        self.assertEqual(sum(event.is_finish for event in events), 1)
        self.assertEqual(sum(event.event_type is LlmEventType.DELTA for event in events), 3)
        self.assertEqual(sum(event.event_type is LlmEventType.USAGE for event in events), 1)

    async def test_llm_cancel_suppresses_late_delta_and_finish(self) -> None:
        model = ScriptedLLM(LlmScenario(interval_ms=100))
        stream = model.generate("generation-cancel")
        first = await anext(stream)
        self.assertTrue(first.is_delta)
        await model.cancel("generation-cancel")
        self.assertEqual([event async for event in stream], [])

    async def test_tts_format_sequence_and_unique_eos(self) -> None:
        model = ToneTTS(TtsScenario(chunk_count=3, frequency_hz=777.0))
        request = SynthesisRequest("synthesis-1", "voice-1", "hello")
        chunks = [chunk async for chunk in model.synthesize(request)]

        self.assertEqual([chunk.sequence for chunk in chunks], [1, 2, 3])
        self.assertEqual([chunk.media_timestamp_samples for chunk in chunks], [0, 480, 960])
        self.assertEqual(sum(chunk.end_of_stream for chunk in chunks), 1)
        self.assertTrue(chunks[-1].end_of_stream)
        for chunk in chunks:
            self.assertEqual(len(chunk.pcm), 960)
            self.assertEqual(chunk.format, TtsAudioFormat())
        expected_first = ToneTTS(TtsScenario(chunk_count=3, frequency_hz=777.0))._tone_pcm(0)
        self.assertEqual(chunks[0].pcm, expected_first)

    async def test_tts_rejects_wrong_target_format(self) -> None:
        model = ToneTTS()
        request = SynthesisRequest(
            "synthesis-bad-format",
            "voice-1",
            "hello",
            target_audio_format=TtsAudioFormat(sample_rate_hz=16_000),
        )
        with self.assertRaises(Exception) as error:
            await anext(model.synthesize(request))
        _assert_error_code(self, error.exception, "INVALID_ARGUMENT")

    async def test_tts_cancel_suppresses_late_eos(self) -> None:
        model = ToneTTS(TtsScenario(chunk_count=4, chunk_interval_ms=100))
        stream = model.synthesize(SynthesisRequest("synthesis-cancel", "voice-1", "hello"))
        first = await anext(stream)
        self.assertEqual(first.sequence, 1)
        self.assertFalse(first.end_of_stream)
        await model.cancel("synthesis-cancel")
        self.assertEqual([chunk async for chunk in stream], [])

    async def test_voice_conversion_format_marker_sequence_and_eos(self) -> None:
        model = ScriptedVoiceConversion(VoiceConversionScenario(marker_level=777, gain=0.8))
        frames = [
            VoiceConversionAudioFrame(VC_PCM, sequence=1, media_timestamp_samples=0),
            VoiceConversionAudioFrame(VC_PCM, sequence=2, media_timestamp_samples=320),
        ]
        chunks = [
            chunk
            async for chunk in model.convert(frames, voice_stream_id="vc-1", profile_id="test")
        ]

        self.assertEqual([chunk.sequence for chunk in chunks], [1, 2])
        self.assertEqual([chunk.media_timestamp_samples for chunk in chunks], [0, 480])
        self.assertEqual(sum(chunk.end_of_stream for chunk in chunks), 1)
        self.assertEqual(len(chunks[0].pcm), 960)
        self.assertNotEqual(chunks[0].pcm, VC_PCM)
        self.assertEqual(chunks[0].format.sample_rate_hz, 24_000)

    async def test_voice_conversion_rejects_format_and_profile(self) -> None:
        model = ScriptedVoiceConversion()
        bad_frame = VoiceConversionAudioFrame(
            VC_PCM,
            sample_rate_hz=24_000,
        )
        with self.assertRaises(Exception) as format_error:
            [chunk async for chunk in model.convert([bad_frame], voice_stream_id="vc-bad-format")]
        _assert_error_code(self, format_error.exception, "INVALID_ARGUMENT")

        with self.assertRaises(Exception) as profile_error:
            [
                chunk
                async for chunk in model.convert(
                    [VoiceConversionAudioFrame(VC_PCM)],
                    voice_stream_id="vc-bad-profile",
                    profile_id="not-supported",
                )
            ]
        _assert_error_code(self, profile_error.exception, "MODEL_NOT_SUPPORTED")

    async def test_voice_conversion_cancel_suppresses_late_output(self) -> None:
        model = ScriptedVoiceConversion(VoiceConversionScenario(chunk_interval_ms=100))
        stream = model.convert(
            [VoiceConversionAudioFrame(VC_PCM), VoiceConversionAudioFrame(VC_PCM, sequence=2)],
            voice_stream_id="vc-cancel",
        )
        first = await anext(stream)
        self.assertEqual(first.sequence, 1)
        await model.cancel("vc-cancel")
        self.assertEqual([chunk async for chunk in stream], [])


if __name__ == "__main__":
    unittest.main()
