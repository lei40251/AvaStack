from __future__ import annotations

from xavatar.v1 import common_pb2

from .pipeline import PipelineSpec


def pipeline_from_proto(value: common_pb2.PipelineSpec) -> PipelineSpec:
    return PipelineSpec(
        input_mode=common_pb2.InputMode.Name(value.input_mode).removeprefix("INPUT_MODE_"),
        conversation_mode=common_pb2.ConversationMode.Name(value.conversation_mode).removeprefix(
            "CONVERSATION_MODE_"
        ),
        speech_output_mode=common_pb2.SpeechOutputMode.Name(value.speech_output_mode).removeprefix(
            "SPEECH_OUTPUT_MODE_"
        ),
        motion_mode=common_pb2.MotionMode.Name(value.motion_mode).removeprefix("MOTION_MODE_"),
        voice_id=value.voice_id or None,
        voice_conversion_profile_id=value.voice_conversion_profile_id or None,
    )


def pipeline_to_proto(value: PipelineSpec) -> common_pb2.PipelineSpec:
    return common_pb2.PipelineSpec(
        input_mode=common_pb2.InputMode.Value(f"INPUT_MODE_{value.input_mode}"),
        conversation_mode=common_pb2.ConversationMode.Value(
            f"CONVERSATION_MODE_{value.conversation_mode}"
        ),
        speech_output_mode=common_pb2.SpeechOutputMode.Value(
            f"SPEECH_OUTPUT_MODE_{value.speech_output_mode}"
        ),
        motion_mode=common_pb2.MotionMode.Value(f"MOTION_MODE_{value.motion_mode}"),
        voice_id=value.voice_id or "",
        voice_conversion_profile_id=value.voice_conversion_profile_id or "",
    )
