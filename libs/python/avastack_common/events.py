"""会话事件缓冲（Session Event Buffer），服务 Gateway 的 SSE 事件端点。

设计要点（对应 FR-022 SSE 事件需求）：
- 每个 Session 一个事件缓冲实例，容量与存活时间均有上限（有界队列）；
- 事件带单调递增的 event_id，支持“断线重连后按游标回放”，
  以及“检测到缺口（has_gap）”后触发全量重新同步；
- 发布/订阅基于同一个 asyncio.Condition，保证多协程下无竞态；
- 时间戳用 monotonic()（单调时钟），避免系统时间回拨导致裁剪错误。
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True, slots=True)
class Event:
    """一条不可变会话事件。

    - event_id：单调递增的全局序号（用于回放游标与缺口检测）；
    - event_type：事件类型字符串（如状态变更、字幕、动作结果等）；
    - data：事件负载（任意结构化字典）；
    - created_at：monotonic() 单调时钟时间戳，用于按时间裁剪。
    """

    event_id: int
    event_type: str
    data: dict[str, object]
    created_at: float


class EventBuffer:
    """Bounded per-session replay buffer used by the Gateway SSE endpoint."""

    def __init__(self, max_events: int = 256, max_age_seconds: float = 30.0) -> None:
        # deque(maxlen=...) 满员时自动丢弃最旧事件，天然实现“有界”；
        # _next_id 从 1 开始递增，保证同一缓冲内 event_id 不重复。
        self._events: deque[Event] = deque(maxlen=max_events)
        self._max_age_seconds = max_age_seconds
        self._next_id = 1
        # 条件变量同时保护发布与订阅等待，避免“先查后等”的竞态窗口。
        self._condition = asyncio.Condition()

    async def publish(self, event_type: str, data: dict[str, object]) -> Event:
        """发布一条新事件并唤醒所有订阅者。

        参数：
            event_type: 事件类型字符串；
            data: 事件负载字典。
        返回：
            已发布（且已分配 event_id）的 Event 对象。
        """
        async with self._condition:
            event = Event(self._next_id, event_type, data, monotonic())
            self._next_id += 1
            self._events.append(event)
            self._trim()
            # notify_all 而不是 notify(1)：可能有多个 SSE 连接在等待同一缓冲。
            self._condition.notify_all()
            return event

    def replay_after(self, event_id: int) -> tuple[Event, ...]:
        """返回 event_id 之后的所有事件（按顺序），供重连回放。"""
        self._trim()
        return tuple(event for event in self._events if event.event_id > event_id)

    def has_gap(self, event_id: int) -> bool:
        """判断给定的游标是否已经落后到缓冲之外（存在事件缺口）。

        若客户端持有的 event_id 小于缓冲中最早事件的前一个编号，
        说明中间事件已被裁剪，客户端需要全量重新同步。
        """
        self._trim()
        return bool(self._events and event_id < self._events[0].event_id - 1)

    async def subscribe(self, after: int = 0) -> AsyncIterator[Event]:
        """异步迭代器：持续产出 after 之后的新事件。

        用法：`async for event in buffer.subscribe(cursor): ...`。
        内部先回放已有事件（同步推进游标），没有新事件时
        在条件变量上等待发布；等待期间可安全退出迭代。
        """
        cursor = after
        while True:
            ready = self.replay_after(cursor)
            if ready:
                for event in ready:
                    cursor = event.event_id
                    yield event
                continue
            # 无新事件：挂起等待 publish 唤醒（被唤醒后回到循环顶部重查）。
            async with self._condition:
                await self._condition.wait()

    def _trim(self) -> None:
        """按存活时间裁剪队头：丢弃超过 max_age_seconds 的旧事件。"""
        cutoff = monotonic() - self._max_age_seconds
        while self._events and self._events[0].created_at < cutoff:
            self._events.popleft()
