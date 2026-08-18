# ============================================================================
# asr_service 包：确定性（脚本化）ASR 模型 mock 核心
# ----------------------------------------------------------------------------
# 本包刻意只暴露"普通 Python 对象"（dataclass 与异步迭代器），而不暴露
# 生成的 protobuf 类：这样模型行为可以脱离传输层独立测试，协议转换
# （protobuf 与内部对象之间的互转）留给将来的 gRPC 适配层（server.py）。
# 以下为原始英文 docstring，保留原样。
"""Deterministic ASR model mock core.

The package deliberately exposes plain Python objects instead of generated
protobuf classes.  This keeps the model behaviour independently testable and
leaves protocol conversion to the future gRPC adapter.
"""

# 从核心实现模块 core.py 显式导入全部公开符号（而非 `import *`），
# 以便静态检查工具精确追踪符号来源，并让 __all__ 成为公开 API 的权威清单。
from .core import (
    AsrAudioFrame,
    AsrEvent,
    AsrEventType,
    AsrFrame,
    AsrScenario,
    AudioFrame,
    ScriptedASR,
    ScriptedAsr,
    ScriptedAsrModel,
    SpeechBoundaryType,
)

# __all__ 声明包的公开 API 面：外部调用方只能依赖这里列出的名字。
__all__ = [
    "AsrAudioFrame",
    "AsrFrame",
    "AudioFrame",
    "AsrEvent",
    "AsrEventType",
    "AsrScenario",
    "ScriptedASR",
    "ScriptedAsr",
    "ScriptedAsrModel",
    "SpeechBoundaryType",
]
