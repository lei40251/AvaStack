# ============================================================================
# tts_service 包：确定性（脚本化）TTS 模型 mock 核心
# ----------------------------------------------------------------------------
# 与 asr_service / llm_service 相同，本包只暴露普通 Python 对象（音频块、
# 格式描述、合成请求等），不依赖生成的 protobuf 类；协议转换由 gRPC
# 适配层（server.py）负责。以下为原始英文 docstring，保留原样。
"""Deterministic TTS model mock core."""

# 从核心实现模块 core.py 显式导入全部公开符号（而非 `import *`），
# 以便静态检查工具精确追踪符号来源，并让 __all__ 成为公开 API 的权威清单。
from .core import (
    AudioChunk,
    AudioFormat,
    SynthesisRequest,
    ToneTTS,
    ToneTts,
    ToneTtsModel,
    TtsScenario,
)

# __all__ 声明包的公开 API 面：外部调用方只能依赖这里列出的名字。
__all__ = [
    "AudioChunk",
    "AudioFormat",
    "SynthesisRequest",
    "ToneTTS",
    "ToneTts",
    "ToneTtsModel",
    "TtsScenario",
]
