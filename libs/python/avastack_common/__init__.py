"""Shared primitives without service business state."""

# avastack_common：AvaStack 的 Python 侧公共库（包导出入口）。
# 本模块只负责“汇总导出”最常用的共享原语，本身不包含任何业务状态；
# 各服务（Gateway / Orchestrator / Avatar / Scheduler 等）统一通过
# `from avastack_common import ...` 获取这些能力，保证公共 API 面单一、稳定。

from .config import AppConfig, load_config
from .errors import AvaStackError, ErrorCode
from .ids import uuid7
from .pipeline import PipelineSpec

# __all__ 限定了 `from avastack_common import *` 时暴露的名字，
# 同时作为本包公开 API 的“白名单清单”，防止内部实现细节意外泄漏到公共面。
__all__ = ["AppConfig", "ErrorCode", "PipelineSpec", "AvaStackError", "load_config", "uuid7"]
