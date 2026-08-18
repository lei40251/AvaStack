"""ID 生成工具：提供不依赖 Python 3.14 的 RFC 9562 UUIDv7 实现。

UUIDv7 以 48 位毫秒时间戳开头（可按时间排序），后跟随机位，
适用于需要“可排序、无中心、碰撞概率低”的全局 ID 场景
（会话 ID、请求 ID 等）。本实现用标准库 secrets/uuid 拼装，
避免依赖高版本 Python 的内置 uuid.uuid7。
"""

from __future__ import annotations

import secrets
import time
import uuid


def uuid7(timestamp_ms: int | None = None) -> str:
    """Return a RFC 9562 UUIDv7 without relying on Python 3.14's uuid.uuid7."""

    # 未显式传入时取当前 Unix 毫秒时间戳（用 time_ns 避免浮点误差）。
    unix_ms = int(time.time_ns() // 1_000_000 if timestamp_ms is None else timestamp_ms)
    # UUIDv7 的时间戳字段只有 48 位，越界时间戳无法编码，直接拒绝。
    if not 0 <= unix_ms < 1 << 48:
        raise ValueError("timestamp_ms is outside UUIDv7's 48-bit range")
    # 74 位真随机数（secrets 为密码学安全随机源），后续按位域切分。
    random_bits = secrets.randbits(74)
    # 按 UUIDv7 位布局拼装 128 位值：
    #   [127:80] 毫秒时间戳 | [79:76] 版本号 7（UUIDv7 标识）
    #   | [75:64] 12 位随机 | [63:62] 变体位 10（RFC 4122）
    #   | [61:0] 62 位随机。
    value = unix_ms << 80
    value |= 0x7 << 76
    value |= ((random_bits >> 62) & 0xFFF) << 64
    value |= 0b10 << 62
    value |= random_bits & ((1 << 62) - 1)
    return str(uuid.UUID(int=value))
