"""Compatibility import surface for the scripted voice conversion core."""

# 兼容导入面：把 voice_conversion_service.core 的全部公开符号原样再导出，
# 使依赖 voice_conversion_service.mock 的旧代码无需改动即可继续使用。
# 通配导入配合 noqa 标记，避免 ruff 对 F401/F403 的告警。
from .core import *  # noqa: F401,F403
