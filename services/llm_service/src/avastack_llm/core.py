# ============================================================================
# avastack_llm.core：为按 monorepo 包约定编写的适配层提供兼容模块。
# 直接复用 llm_service.core 的实现，避免符号重复定义。
# ============================================================================
"""Compatibility module for adapters using the monorepo package convention."""

from llm_service.core import *  # noqa: F401,F403
