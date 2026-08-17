from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum

from xavatar.v1 import orchestrator_pb2
from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.ids import uuid7
from xavatar_common.pipeline import InputMode, PipelineSpec


class TurnStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    RECOGNIZING = "RECOGNIZING"
    GENERATING = "GENERATING"
    SYNTHESIZING = "SYNTHESIZING"
    PLAYING = "PLAYING"
    COMPLETED = "COMPLETED"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"


class OrchestratorEventLog:
    """Bounded, per-session event stream shared by control and media RPCs."""

    def __init__(self, max_events: int = 512) -> None:
        self._events: deque[orchestrator_pb2.OrchestratorEvent] = deque(maxlen=max_events)
        self._next_id = 1
        self._condition = asyncio.Condition()

    async def publish(
        self, event: orchestrator_pb2.OrchestratorEvent
    ) -> orchestrator_pb2.OrchestratorEvent:
        stored = orchestrator_pb2.OrchestratorEvent()
        stored.CopyFrom(event)
        async with self._condition:
            stored.event_id = self._next_id
            stored.server_time_unix_ms = int(time.time() * 1000)
            self._next_id += 1
            self._events.append(stored)
            self._condition.notify_all()
        result = orchestrator_pb2.OrchestratorEvent()
        result.CopyFrom(stored)
        return result

    async def subscribe(self, after_event_id: int = 0) -> AsyncIterator:
        cursor = after_event_id
        while True:
            async with self._condition:
                await self._condition.wait_for(
                    lambda cursor=cursor: any(
                        event.event_id > cursor for event in self._events
                    )
                )
                ready = [event for event in self._events if event.event_id > cursor]
            if ready:
                for stored in ready:
                    event = orchestrator_pb2.OrchestratorEvent()
                    event.CopyFrom(stored)
                    cursor = event.event_id
                    yield event


@dataclass(slots=True)
class SessionRuntime:
    session_id: str
    tenant_id: str
    pipeline: PipelineSpec
    avatar_endpoint: str
    avatar_session_id: str
    generation: int = 1
    active_turn_id: str | None = None
    turn_status: TurnStatus | None = None
    history: list[dict[str, str]] = field(default_factory=list)
    processed_events: dict[str, dict[str, object]] = field(default_factory=dict)
    applied_side_effects: set[str] = field(default_factory=set)
    events: OrchestratorEventLog = field(default_factory=OrchestratorEventLog)
    active_turn_task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class OrchestratorState:
    def __init__(self) -> None:
        self._sessions: dict[str, SessionRuntime] = {}
        self._lock = asyncio.Lock()

    async def start_session(self, runtime: SessionRuntime) -> SessionRuntime:
        async with self._lock:
            existing = self._sessions.get(runtime.session_id)
            if existing:
                if existing.pipeline != runtime.pipeline:
                    raise XAvatarError(ErrorCode.ALREADY_EXISTS, "Session PipelineSpec differs")
                return existing
            self._sessions[runtime.session_id] = runtime
        return runtime

    async def get(self, session_id: str) -> SessionRuntime:
        runtime = self._sessions.get(session_id)
        if runtime is None:
            raise XAvatarError(ErrorCode.NOT_FOUND, "orchestrator session not found")
        return runtime

    async def accept_text(
        self,
        session_id: str,
        *,
        event_id: str,
        text: str,
    ) -> dict[str, object]:
        runtime = await self.get(session_id)
        if runtime.pipeline.input_mode is not InputMode.TEXT:
            raise XAvatarError(ErrorCode.INVALID_REQUEST, "TEXT_INPUT requires input_mode=TEXT")
        return await self._accept_turn(runtime, event_id=event_id, text=text)

    async def accept_transcript(
        self,
        session_id: str,
        *,
        event_id: str,
        text: str,
    ) -> dict[str, object]:
        runtime = await self.get(session_id)
        if runtime.pipeline.input_mode is not InputMode.LIVE_AUDIO:
            raise XAvatarError(
                ErrorCode.INVALID_REQUEST, "ASR input requires input_mode=LIVE_AUDIO"
            )
        return await self._accept_turn(runtime, event_id=event_id, text=text)

    async def _accept_turn(
        self, runtime: SessionRuntime, *, event_id: str, text: str
    ) -> dict[str, object]:
        async with runtime.lock:
            if event_id in runtime.processed_events:
                return runtime.processed_events[event_id]
            if runtime.history:
                runtime.generation += 1
            if runtime.active_turn_id:
                if runtime.active_turn_task is not None:
                    runtime.active_turn_task.cancel()
            turn_id = uuid7()
            runtime.active_turn_id = turn_id
            runtime.turn_status = TurnStatus.ACCEPTED
            runtime.history.append({"role": "user", "content": text})
            result = {"turn_id": turn_id, "generation": runtime.generation}
            runtime.processed_events[event_id] = result
            return result

    async def interrupt(self, session_id: str, *, event_id: str) -> dict[str, object]:
        runtime = await self.get(session_id)
        runtime.pipeline.assert_interrupt_supported()
        async with runtime.lock:
            existing = runtime.processed_events.get(event_id)
            if existing:
                return existing
            if runtime.active_turn_id is None:
                raise XAvatarError(ErrorCode.FAILED_PRECONDITION, "no active Turn to interrupt")
            old_turn = runtime.active_turn_id
            runtime.generation += 1
            runtime.turn_status = TurnStatus.INTERRUPTED
            runtime.active_turn_id = None
            if runtime.active_turn_task is not None:
                runtime.active_turn_task.cancel()
                runtime.active_turn_task = None
            result = {
                "interrupted_turn_id": old_turn,
                "generation": runtime.generation,
            }
            runtime.processed_events[event_id] = result
            return result

    async def bind_turn_task(
        self, session_id: str, *, turn_id: str, task: asyncio.Task[None]
    ) -> bool:
        runtime = await self.get(session_id)
        async with runtime.lock:
            if runtime.active_turn_id != turn_id:
                task.cancel()
                return False
            runtime.active_turn_task = task
            return True

    async def claim_side_effect(self, session_id: str, *, event_id: str) -> bool:
        """Atomically ensure an idempotent command drives downstream effects once."""
        runtime = await self.get(session_id)
        async with runtime.lock:
            if event_id in runtime.applied_side_effects:
                return False
            runtime.applied_side_effects.add(event_id)
            return True

    async def complete_turn(self, session_id: str, *, turn_id: str, text: str) -> bool:
        runtime = await self.get(session_id)
        async with runtime.lock:
            if runtime.active_turn_id != turn_id:
                return False
            runtime.history.append({"role": "assistant", "content": text})
            runtime.turn_status = TurnStatus.COMPLETED
            runtime.active_turn_id = None
            runtime.active_turn_task = None
            return True

    async def stop_session(self, session_id: str) -> bool:
        async with self._lock:
            runtime = self._sessions.pop(session_id, None)
        if runtime is None:
            return False
        if runtime.active_turn_task is not None:
            runtime.active_turn_task.cancel()
            await asyncio.gather(runtime.active_turn_task, return_exceptions=True)
        return True
