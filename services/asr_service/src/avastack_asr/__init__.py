# ============================================================================
# avastack_asr 包：avastack 前缀的规范化导入面。
# 本包存在的意义：monorepo 内既有调用方习惯从 `avastack_<svc>` 导入服务
# 核心（与生成的 proto 包名 avastack.v1 风格一致），这里把 asr_service 的
# 全部公开符号原样再导出，让两种导入路径都能工作。
# ============================================================================
"""Canonical avastack-prefixed import surface for the ASR mock core."""

# 通配导入 + noqa：此处的"未使用/未定义"告警属于预期的再导出行为，
# 因此用 # noqa: F401,F403 显式告知静态检查工具忽略。
from asr_service import *  # noqa: F401,F403
