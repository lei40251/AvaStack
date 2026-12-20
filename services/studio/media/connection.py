"""会话只依赖连接状态、诊断和释放接口，媒体帧由各接入端收发。

功能：定义 MediaConnection 协议：会话需要的连接状态、统计与关闭接口。
上游：session/session.py。
下游：Python 标准库 typing。
"""
from typing import Protocol  # 标准库 typing：类型注解


# Protocol 是结构化类型接口，约束 Session 所需要的方法；WebRTC 与 SIP 均可用自己的实现满足它
class MediaConnection(Protocol):
    # connected 属性返回底层连接是否已就绪，供业务状态检查
    @property
    def connected(self) -> bool: ...

    # trace_fields 提供此连接特有的诊断字段
    def trace_fields(self) -> dict: ...

    # rtp_snapshot 异步读取包计数等状态；close 异步释放底层媒体及信令资源
    async def rtp_snapshot(self) -> list[dict]: ...

    async def close(self) -> None: ...
