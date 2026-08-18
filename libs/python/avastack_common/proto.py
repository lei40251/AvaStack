"""PipelineSpec 与 protobuf（common.proto）之间的双向映射。

gateway-v1 的 HTTP 契约与跨进程 gRPC 契约都以同一组模式字段表达
PipelineSpec；本模块负责在 avastack_common.pipeline.PipelineSpec 与
avastack.v1.common_pb2.PipelineSpec 之间无损转换：
- proto 枚举名带 INPUT_MODE_/CONVERSATION_MODE_ 等前缀，内部模型不带，
  转换时用 removeprefix 去掉前缀（反向转换时加回）；
- 可空字符串（voice_id / voice_conversion_profile_id）在 proto 侧用空串
  表示缺省，内部模型用 None 表示缺省。
"""

from __future__ import annotations

from avastack.v1 import common_pb2

from .pipeline import PipelineSpec


def pipeline_from_proto(value: common_pb2.PipelineSpec) -> PipelineSpec:
    """把 proto PipelineSpec 转换为内部不可变 PipelineSpec。

    参数：
        value: avastack.v1.common_pb2.PipelineSpec（来自 gRPC 请求）。
    返回：
        等价的内部 PipelineSpec；枚举名去掉协议前缀，空串转 None。
    """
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
    """把内部不可变 PipelineSpec 转换为 proto PipelineSpec。

    参数：
        value: 内部 PipelineSpec。
    返回：
        等价的 avastack.v1.common_pb2.PipelineSpec；枚举名加回协议前缀，
        None 转空串（proto3 字符串字段无 null 表示）。
    """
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
