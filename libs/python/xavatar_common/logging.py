from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

SENSITIVE_KEYS = {"authorization", "pcm", "sdp", "token", "api_secret", "prompt", "response"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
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
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging(service: str, level: int = logging.INFO) -> logging.Logger:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(service)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def redact_mapping(value: dict[str, object]) -> dict[str, object]:
    return {
        key: "[REDACTED]" if key.lower() in SENSITIVE_KEYS else nested
        for key, nested in value.items()
    }
