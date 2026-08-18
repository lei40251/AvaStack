"""Compatibility import surface for the scripted ASR core."""

# 中文说明：本模块是 asr_service.core 的"兼容导入面"（compat surface）。
# 早期调用方可能习惯从 `asr_service.mock` 导入 mock 模型，这里把 core
# 模块的全部公开符号原样再导出（`import *`），无需改动即可继续工作。
# 行尾的 # noqa: F401,F403 标记用于告知静态检查工具：通配导入产生的
# "未使用/未定义"告警属于本模块的预期行为，不需要报错。

from .core import *  # noqa: F401,F403
