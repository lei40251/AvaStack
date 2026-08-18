"""ASR / LLM / TTS / Voice Conversion 确定性 Mock 的单元测试。

验证 Mock 模型服务对外契约（不依赖 gRPC，直接异步消费模型对象流）：
- FR-004 / TEST-CT-004：ASR 流式识别——20 ms PCM 输入、partial 递增、
  唯一 final、语音边界与取消语义；
- FR-005 / TEST-CT-005：LLM 流式生成——delta 序列递增、唯一 finish、
  取消后无有效旧事件；
- FR-006 / TEST-CT-006：TTS 流式合成——PCM 格式/长度正确、序列连续、
  唯一 EOS、取消整句有效；
- FR-033 / TEST-CT-021：Voice Conversion——输入 16 kHz、输出 24 kHz、
  sequence/timebase 连续、取消释放状态。
"""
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

# 20 ms @ 16 kHz 单声道 PCM（16_000 * 0.02 * 2 字节 = 640 字节），作为 ASR 标准输入帧。
ASR_PCM = b"\x00" * 640
# 16 kHz 单声道 20 ms 的 16 位有符号采样（320 个样本），作为 Voice Conversion 标准输入帧。
VC_PCM = struct.pack("<320h", *([1000] * 320))


def _assert_error_code(test: unittest.TestCase, error: BaseException, expected: str) -> None:
    """断言异常携带的错误码字符串与期望值一致。

    兼容 Mock 直接抛出的异常形态（错误码可能位于异常的 code 字段或其
    .value 属性上），供各“拒绝非法输入”用例复用。
    """
    actual = getattr(getattr(error, "code", None), "value", getattr(error, "code", None))
    test.assertEqual(actual, expected)


class ModelMockTests(unittest.IsolatedAsyncioTestCase):
    """四种确定性 Mock 模型的契约单元测试。

    每个用例直接构造模型对象并消费其异步事件/块流，验证序列号、
    终态唯一性、格式约束与取消语义，为 TEST-CT-004/005/006/021
    提供进程内证据。
    """
    async def test_asr_normal_boundaries_partials_and_single_final(self) -> None:
        """ASR 正常识别流（TEST-CT-004，FR-004）。

        两帧标准 20 ms 音频应依次产出 SPEECH_START、两个 PARTIAL
        （revision 递增）、唯一 FINAL 与 SPEECH_END；整条流中 final
        与语音边界事件都必须恰好出现一次。
        """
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
        """ASR 非法输入拒绝（TEST-CT-004，FR-004）。

        - 非 20 ms 的帧（639 字节）必须在进入流时抛出 INVALID_ARGUMENT；
        - 序列号不连续（sequence 1 后直接 3）同样必须抛出 INVALID_ARGUMENT。
        """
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
        """ASR 取消语义（TEST-CT-004，FR-004）。

        取消后，本应延迟到达的 final 与语音边界事件必须被抑制，
        流直接结束（取消停止输出）。
        """
        model = ScriptedASR(AsrScenario(final_delay_ms=100))
        stream = model.recognize([AsrAudioFrame(ASR_PCM)], stream_id="asr-cancel")
        first = await anext(stream)
        self.assertEqual(first.event_type, AsrEventType.SPEECH_START)
        await model.cancel("asr-cancel")
        self.assertEqual([event async for event in stream], [])

    async def test_llm_sequence_and_unique_finish(self) -> None:
        """LLM 流式生成契约（TEST-CT-005，FR-005）。

        delta 事件 sequence 从 1 连续递增，finish 与 usage 事件各自唯一
        出现一次（首 delta 前允许重试，见 TEST-CT-005 通过条件）。
        """
        model = ScriptedLLM(LlmScenario(deltas=("a", "b", "c"), include_usage=True))
        events = [
            event async for event in model.generate("generation-1", generation_id="generation-1")
        ]

        self.assertEqual([event.sequence for event in events], [1, 2, 3, 4, 5])
        self.assertEqual(sum(event.is_finish for event in events), 1)
        self.assertEqual(sum(event.event_type is LlmEventType.DELTA for event in events), 3)
        self.assertEqual(sum(event.event_type is LlmEventType.USAGE for event in events), 1)

    async def test_llm_cancel_suppresses_late_delta_and_finish(self) -> None:
        """LLM 取消语义（TEST-CT-005，FR-005）。

        取消后，迟到的 delta 与 finish 事件必须全部被抑制，流立即结束，
        客户端不会收到取消后的旧事件。
        """
        model = ScriptedLLM(LlmScenario(interval_ms=100))
        stream = model.generate("generation-cancel")
        first = await anext(stream)
        self.assertTrue(first.is_delta)
        await model.cancel("generation-cancel")
        self.assertEqual([event async for event in stream], [])

    async def test_tts_format_sequence_and_unique_eos(self) -> None:
        """TTS 流式合成契约（TEST-CT-006，FR-006）。

        验证 24 kHz 单声道 20 ms 块：sequence 连续、媒体时间戳按 480
        采样递增、EOS 唯一且位于末尾；每块 PCM 长度为 960 字节且格式
        与目标 AudioFormat 一致；首块 PCM 与 ToneTTS 的确定性音调一致。
        """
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
        """TTS 目标格式校验（TEST-CT-006，FR-006）。

        请求指定 16 kHz 目标格式（与 TTS 固定输出 24 kHz 冲突）时，
        必须抛出 INVALID_ARGUMENT。
        """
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
        """TTS 取消语义（TEST-CT-006，FR-006）。

        取消后，本应延迟到达的 EOS 必须被抑制（取消整句有效）。
        """
        model = ToneTTS(TtsScenario(chunk_count=4, chunk_interval_ms=100))
        stream = model.synthesize(SynthesisRequest("synthesis-cancel", "voice-1", "hello"))
        first = await anext(stream)
        self.assertEqual(first.sequence, 1)
        self.assertFalse(first.end_of_stream)
        await model.cancel("synthesis-cancel")
        self.assertEqual([chunk async for chunk in stream], [])

    async def test_voice_conversion_format_marker_sequence_and_eos(self) -> None:
        """Voice Conversion 输出契约（TEST-CT-021，FR-033）。

        输入两帧 16 kHz 帧应输出两段 24 kHz PCM（每段 960 字节），
        sequence 与媒体时间戳连续、EOS 唯一；marker_level 使输出 PCM
        与输入不同（可验证的确定性变声），且输出采样率为 24 kHz。
        """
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
        """Voice Conversion 非法输入与不支持 Profile（TEST-CT-021，FR-033）。

        - 输入帧采样率非 16 kHz（此处为 24 kHz）必须抛出 INVALID_ARGUMENT；
        - 不支持的 voice_conversion_profile_id 必须抛出
          MODEL_NOT_SUPPORTED（失败不得静默回退原声）。
        """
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
        """Voice Conversion 取消语义（TEST-CT-021，FR-033）。

        取消后，迟到的转换输出必须被抑制，流立即结束（取消释放状态）。
        """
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
