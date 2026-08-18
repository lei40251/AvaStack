"""Deterministic Voice Conversion model mock core."""

# ---------------------------------------------------------------------------
# voice_conversion_service 包：确定性的语音转换（Voice Conversion）模型模拟核心。
# ---------------------------------------------------------------------------
# 本包不依赖任何传输层（gRPC / WebRTC 适配由 server.py 或部署镜像提供），
# 只实现与传输无关的转换逻辑：
#   * 输入 16 kHz 单声道 PCM_S16LE，输出 24 kHz 单声道 PCM_S16LE（20 ms 帧）；
#   * 转换过程是确定性的（线性插值重采样 + 增益 + 正弦标记音），便于测试断言；
#   * 支持有状态的连续流式转换（按 voice_stream_id 独立管理流与取消）。
# 此处集中再导出核心模块中最常用的类型与常量，作为包的公开 API 面。
# ---------------------------------------------------------------------------
from .core import (
    AudioChunk,
    AudioFormat,
    AudioFrame,
    ScriptedVoiceConversion,
    ScriptedVoiceConversionModel,
    ScriptedVoiceConverter,
    VoiceConversionAudioFrame,
    VoiceConversionScenario,
    VoiceConversionStart,
)

# 公开 API 列表：定义 from voice_conversion_service import * 时导出的符号集合。
__all__ = [
    "AudioChunk",
    "AudioFrame",
    "AudioFormat",
    "VoiceConversionAudioFrame",
    "VoiceConversionScenario",
    "VoiceConversionStart",
    "ScriptedVoiceConversion",
    "ScriptedVoiceConversionModel",
    "ScriptedVoiceConverter",
]
