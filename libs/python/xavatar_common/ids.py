from __future__ import annotations

import secrets
import time
import uuid


def uuid7(timestamp_ms: int | None = None) -> str:
    """Return a RFC 9562 UUIDv7 without relying on Python 3.14's uuid.uuid7."""

    unix_ms = int(time.time_ns() // 1_000_000 if timestamp_ms is None else timestamp_ms)
    if not 0 <= unix_ms < 1 << 48:
        raise ValueError("timestamp_ms is outside UUIDv7's 48-bit range")
    random_bits = secrets.randbits(74)
    value = unix_ms << 80
    value |= 0x7 << 76
    value |= ((random_bits >> 62) & 0xFFF) << 64
    value |= 0b10 << 62
    value |= random_bits & ((1 << 62) - 1)
    return str(uuid.UUID(int=value))
