"""统一错误码与结构化错误类型（跨进程错误契约的核心）。

本模块定义 AvaStack 所有服务共用的错误语义：
- ErrorCode：业务错误码枚举，与 api/proto/avastack/v1 及 Gateway 对外
  HTTP 契约中的错误约定对齐（参见 docs/architecture/09-state-errors.md 的错误码表）；
- HTTP_STATUS：错误码 -> HTTP 状态码 的映射，供 Gateway 把内部错误翻译为
  对客户端的 HTTP 响应；
- AvaStackError：携带 code/retryable/details 的结构化异常，服务内任何可预期
  失败都应抛出该类型，由各服务边界统一转换为 gRPC 或 HTTP 错误
  （gRPC 侧的转换见 grpc_runtime.py）。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """业务错误码（StrEnum，取值即字符串本身，便于序列化与比较）。

    与 Google API 错误模型对齐，覆盖请求校验、认证授权、资源状态、
    模型/特性能力与系统故障等类别；每个错误码在 HTTP_STATUS 中有唯一
    映射，避免各服务自行发明错误语义导致客户端无法统一处理。
    """

    # ---- 客户端请求问题 ----
    INVALID_REQUEST = "INVALID_REQUEST"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    # ---- 认证与授权 ----
    UNAUTHENTICATED = "UNAUTHENTICATED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    # ---- 资源与状态 ----
    NOT_FOUND = "NOT_FOUND"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    FAILED_PRECONDITION = "FAILED_PRECONDITION"
    RESOURCE_EXHAUSTED = "RESOURCE_EXHAUSTED"
    # ---- 模型/特性能力 ----
    MODEL_NOT_SUPPORTED = "MODEL_NOT_SUPPORTED"
    UNSUPPORTED_ACTION = "UNSUPPORTED_ACTION"
    FEATURE_DISABLED = "FEATURE_DISABLED"
    # ---- 并发/版本 ----
    VERSION_CONFLICT = "VERSION_CONFLICT"
    # ---- 时序与系统 ----
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    CANCELLED = "CANCELLED"
    INTERNAL = "INTERNAL"
    UNAVAILABLE = "UNAVAILABLE"


# 错误码 -> HTTP 状态码 的映射表（只读常量）。
# Gateway 边界据此把 AvaStackError 序列化为对浏览器的 HTTP 响应；
# 部分错误码映射到同一状态码（如 400/409/422），但错误码本身保持区分度。
HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.INVALID_ARGUMENT: 400,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.PERMISSION_DENIED: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.ALREADY_EXISTS: 409,
    ErrorCode.FAILED_PRECONDITION: 409,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.RESOURCE_EXHAUSTED: 429,
    ErrorCode.MODEL_NOT_SUPPORTED: 422,
    ErrorCode.UNSUPPORTED_ACTION: 422,
    ErrorCode.FEATURE_DISABLED: 404,
    ErrorCode.DEADLINE_EXCEEDED: 504,
    ErrorCode.CANCELLED: 499,
    ErrorCode.INTERNAL: 500,
    ErrorCode.UNAVAILABLE: 503,
}


class AvaStackError(Exception):
    """AvaStack 统一的业务异常类型。

    属性：
        code: 业务错误码（ErrorCode 枚举）；
        message: 面向用户/日志的简短错误描述；
        retryable: 是否为可重试错误（如瞬态不可用），供幂等重试策略判断；
        details: 附加的结构化诊断信息（可空字典）。
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        """构造业务异常。

        参数：
            code: 业务错误码；
            message: 错误描述；
            retryable: 是否可安全重试，默认 False；
            details: 附加诊断详情，默认空字典。
        """
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}

    @property
    def http_status(self) -> int:
        """返回该错误码对应的 HTTP 状态码（查 HTTP_STATUS 表）。"""
        return HTTP_STATUS[self.code]

    def as_dict(self, request_id: str) -> dict[str, Any]:
        """序列化为 Gateway 对外错误响应体（ErrorEnvelope 结构）。

        参数：
            request_id: 当前请求的请求 ID，便于客户端与服务端日志对账。
        返回：
            形如 {"error": {code, message, retryable, request_id, details}} 的字典。
        """
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
                "request_id": request_id,
                "details": self.details,
            }
        }
