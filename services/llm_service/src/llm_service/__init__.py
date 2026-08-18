# ============================================================================
# llm_service 包：确定性（脚本化）LLM 模型 mock 核心
# ----------------------------------------------------------------------------
# 与 asr_service 相同，本包只暴露普通 Python 对象，不暴露生成的 protobuf
# 类：核心行为可脱离传输层独立测试，协议转换留给 gRPC 适配层（server.py）。
# 以下为原始英文 docstring，保留原样。
"""Deterministic LLM model mock core."""

# 从核心实现模块 core.py 显式导入全部公开符号（而非 `import *`），
# 以便静态检查工具精确追踪符号来源，并让 __all__ 成为公开 API 的权威清单。
from .core import (
    Finish,
    GenerateRequest,
    LlmEvent,
    LlmEventType,
    LlmScenario,
    ScriptedLLM,
    ScriptedLlm,
    ScriptedLlmModel,
    Usage,
)

# __all__ 声明包的公开 API 面：外部调用方只能依赖这里列出的名字。
__all__ = [
    "Finish",
    "GenerateRequest",
    "LlmEvent",
    "LlmEventType",
    "ScriptedLLM",
    "ScriptedLlm",
    "ScriptedLlmModel",
    "LlmScenario",
    "Usage",
]
