from __future__ import annotations

import pytest
from pydantic import ValidationError
from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.pipeline import PipelineSpec


def test_ai_voice_pipeline_is_valid_and_immutable() -> None:
    pipeline = PipelineSpec(
        input_mode="LIVE_AUDIO",
        conversation_mode="LLM_CHAT",
        speech_output_mode="TTS",
        motion_mode="HYBRID",
        voice_id="voice-test",
    )
    assert pipeline.has_turns
    with pytest.raises(ValidationError):
        pipeline.voice_id = "changed"  # type: ignore[misc]


def test_direct_pipeline_rejects_interrupt() -> None:
    pipeline = PipelineSpec(
        input_mode="LIVE_AUDIO",
        conversation_mode="BYPASS",
        speech_output_mode="PASSTHROUGH",
        motion_mode="AUDIO_REACTIVE",
    )
    with pytest.raises(XAvatarError) as caught:
        pipeline.assert_interrupt_supported()
    assert caught.value.code is ErrorCode.FAILED_PRECONDITION


@pytest.mark.parametrize(
    "values",
    [
        {
            "input_mode": "LIVE_AUDIO",
            "conversation_mode": "BYPASS",
            "speech_output_mode": "TTS",
            "motion_mode": "MANUAL",
            "voice_id": "voice-test",
        },
        {
            "input_mode": "LIVE_AUDIO",
            "conversation_mode": "BYPASS",
            "speech_output_mode": "VOICE_CONVERSION",
            "motion_mode": "AUDIO_REACTIVE",
        },
        {
            "input_mode": "LIVE_AUDIO",
            "conversation_mode": "BYPASS",
            "speech_output_mode": "PASSTHROUGH",
            "motion_mode": "TEXT_SEMANTIC",
        },
    ],
)
def test_invalid_pipeline_combinations_fail_before_allocation(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate(values)
