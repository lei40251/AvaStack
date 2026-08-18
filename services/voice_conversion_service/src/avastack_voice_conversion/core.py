"""Compatibility module for adapters using the monorepo package convention."""

# 兼容模块：供遵循 monorepo 包约定的适配层按 avastack_voice_conversion.core 导入，
# 原样再导出 voice_conversion_service.core 的全部公开符号。
# 通配导入配合 noqa 标记，避免 ruff 对 F401/F403 的告警。
from voice_conversion_service.core import *  # noqa: F401,F403
