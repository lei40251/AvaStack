"""会话目录（Session Directory）服务包。

导出会话记录的存储抽象：MemoryDirectory 与 RedisDirectory 均实现同一契约
（创建/查询/乐观并发 CAS/终止/清除），SessionRecord/SessionStatus 描述记录与状态。
"""

from .store import MemoryDirectory, SessionRecord, SessionStatus

__all__ = ["MemoryDirectory", "SessionRecord", "SessionStatus"]