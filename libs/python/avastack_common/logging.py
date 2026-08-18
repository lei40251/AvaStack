"""日志基础设施：JSON 结构化日志与敏感字段脱敏。

设计要点：
- 所有服务统一输出 JSON 行日志，便于集中采集与检索（每行一条记录）；
- 日志记录支持注入 service/instance_id/trace_id/request_id/session_id 等
  上下文字段，用于跨进程链路追踪与对账；
- SENSITIVE_KEYS 中列出的键在 redact_mapping 中会被替换为 [REDACTED]，
  避免把 PCM 音频、SDP、令牌、提示词等敏感内容写入日志。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

# 需要脱敏的键名（小写匹配）。覆盖认证、媒体协商与模型输入输出等敏感数据；
# 注意：仅对“映射型负载”生效，需在写日志前显式调用 redact_mapping。
SENSITIVE_KEYS = {"authorization", "pcm", "sdp", "token", "api_secret", "prompt", "response"}


class JsonFormatter(logging.Formatter):
    """把日志记录格式化为单行 JSON。

    除标准字段外，用 getattr 读取记录上可选的上下文属性
    （service/instance_id/trace_id/request_id/tenant_id/session_id/
    generation/operation），缺失时给出默认值，保证输出结构稳定。
    """

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            # 未显式设置 service 时退回 logger 名（record.name）。
            "service": getattr(record, "service", record.name),
            "instance_id": getattr(record, "instance_id", "unknown"),
            "trace_id": getattr(record, "trace_id", None),
            "request_id": getattr(record, "request_id", None),
            "tenant_id": getattr(record, "tenant_id", None),
            "session_id": getattr(record, "session_id", None),
            "generation": getattr(record, "generation", None),
            "operation": getattr(record, "operation", None),
            "message": record.getMessage(),
        }
        # ensure_ascii=False 保留中文原文；压缩分隔符空白，利于单行采集。
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging(service: str, level: int = logging.INFO) -> logging.Logger:
    """配置并返回指定服务的 JSON 日志 logger。

    参数：
        service: 服务名（同时作为 logger 名与日志中的 service 字段）；
        level: 日志级别，默认 INFO。
    返回：
        已挂载 JsonFormatter handler 的 logger；重复调用会清空旧 handler，
        保证只输出一份 JSON 日志。
    """
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(service)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    # 关闭向上传播，避免根 logger 再打印一份非 JSON 副本。
    logger.propagate = False
    return logger


def redact_mapping(value: dict[str, object]) -> dict[str, object]:
    """对字典负载做敏感键脱敏（返回新字典，不改动入参）。

    参数：
        value: 待脱敏的映射。
    返回：
        键名（小写后）命中 SENSITIVE_KEYS 的项被替换为 "[REDACTED]"，
        其余项原样保留。
    """
    return {
        key: "[REDACTED]" if key.lower() in SENSITIVE_KEYS else nested
        for key, nested in value.items()
    }
