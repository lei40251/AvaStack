"""Canonical avastack-prefixed import surface for the VC mock core."""

# 规范化的 avastack- 前缀导入面：整体再导出 voice_conversion_service 包的全部
# 公开符号，使按"仓库统一包名约定"（avastack_*）编写的适配层无需改动即可
# 使用模拟核心。通配导入配合 noqa 标记，避免 ruff 对 F401/F403 的告警。
from voice_conversion_service import *  # noqa: F401,F403
