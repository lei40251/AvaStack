"""pipeline 模块（avastack_common.pipeline）的单元测试。

覆盖 PipelineSpec 的关键契约（FR-032、TEST-CT-020）：
1. 合法组合（AI 语音对话）可创建且不可变；
2. 直驱管道（无 Turn）不允许 INTERRUPT，返回 FAILED_PRECONDITION；
3. 表外组合在模型分配前就被拒绝（组合校验发生在创建/校验阶段）。
"""

from __future__ import annotations

import pytest
from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.pipeline import PipelineSpec
from pydantic import ValidationError


def test_ai_voice_pipeline_is_valid_and_immutable() -> None:
    """AI 语音对话组合（LIVE_AUDIO + LLM_CHAT + TTS + HYBRID）应通过校验，
    且 frozen 模型禁止后续修改字段（不可变契约）。"""
    pipeline = PipelineSpec(
        input_mode="LIVE_AUDIO",
        conversation_mode="LLM_CHAT",
        speech_output_mode="TTS",
        motion_mode="HYBRID",
        voice_id="voice-test",
    )
    assert pipeline.has_turns
    # frozen=True 时对字段赋值必须触发 ValidationError。
    with pytest.raises(ValidationError):
        pipeline.voice_id = "changed"  # type: ignore[misc]


def test_direct_pipeline_rejects_interrupt() -> None:
    """原声直驱管道（无 Turn）调用 assert_interrupt_supported 必须抛
    FAILED_PRECONDITION（INTERRUPT 仅适用于存在 Turn/排队输出的组合）。"""
    pipeline = PipelineSpec(
        input_mode="LIVE_AUDIO",
        conversation_mode="BYPASS",
        speech_output_mode="PASSTHROUGH",
        motion_mode="AUDIO_REACTIVE",
    )
    with pytest.raises(AvaStackError) as caught:
        pipeline.assert_interrupt_supported()
    assert caught.value.code is ErrorCode.FAILED_PRECONDITION


@pytest.mark.parametrize(
    "values",
    [
        # 表外组合：LIVE_AUDIO + BYPASS + TTS 不在 v1 白名单中。
        {
            "input_mode": "LIVE_AUDIO",
            "conversation_mode": "BYPASS",
            "speech_output_mode": "TTS",
            "motion_mode": "MANUAL",
            "voice_id": "voice-test",
        },
        # 变声组合缺 voice_conversion_profile_id。
        {
            "input_mode": "LIVE_AUDIO",
            "conversation_mode": "BYPASS",
            "speech_output_mode": "VOICE_CONVERSION",
            "motion_mode": "AUDIO_REACTIVE",
        },
        # 无文本来源却选择 TEXT_SEMANTIC 动作。
        {
            "input_mode": "LIVE_AUDIO",
            "conversation_mode": "BYPASS",
            "speech_output_mode": "PASSTHROUGH",
            "motion_mode": "TEXT_SEMANTIC",
        },
    ],
)
def test_invalid_pipeline_combinations_fail_before_allocation(values: dict[str, str]) -> None:
    """三类非法组合必须在资源分配前被拒绝（ValidationError）。"""
    with pytest.raises(ValidationError):
        PipelineSpec.model_validate(values)
