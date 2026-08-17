from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True, slots=True)
class Event:
    event_id: int
    event_type: str
    data: dict[str, object]
    created_at: float


class EventBuffer:
    """Bounded per-session replay buffer used by the Gateway SSE endpoint."""

    def __init__(self, max_events: int = 256, max_age_seconds: float = 30.0) -> None:
        self._events: deque[Event] = deque(maxlen=max_events)
        self._max_age_seconds = max_age_seconds
        self._next_id = 1
        self._condition = asyncio.Condition()

    async def publish(self, event_type: str, data: dict[str, object]) -> Event:
        async with self._condition:
            event = Event(self._next_id, event_type, data, monotonic())
            self._next_id += 1
            self._events.append(event)
            self._trim()
            self._condition.notify_all()
            return event

    def replay_after(self, event_id: int) -> tuple[Event, ...]:
        self._trim()
        return tuple(event for event in self._events if event.event_id > event_id)

    def has_gap(self, event_id: int) -> bool:
        self._trim()
        return bool(self._events and event_id < self._events[0].event_id - 1)

    async def subscribe(self, after: int = 0) -> AsyncIterator[Event]:
        cursor = after
        while True:
            ready = self.replay_after(cursor)
            if ready:
                for event in ready:
                    cursor = event.event_id
                    yield event
                continue
            async with self._condition:
                await self._condition.wait()

    def _trim(self) -> None:
        cutoff = monotonic() - self._max_age_seconds
        while self._events and self._events[0].created_at < cutoff:
            self._events.popleft()
