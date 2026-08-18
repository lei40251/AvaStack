"""编排器会话状态机：管理每个 Session 的回合（Turn）、代次（generation）与幂等副作用。

本模块是编排器的核心内存状态：OrchestratorEventLog 提供有界、按会话的事件流
（供 SSE 断点续传），SessionRuntime 描述单个会话的运行态，OrchestratorState 负责
回合推进、打断、副作用原子认领与会话终止。所有变更都在 asyncio.Lock 下串行化，
保证控制面与媒体面的并发调用不会相互破坏（FR-008 / FR-022 / FR-032）。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum

from avastack.v1 import orchestrator_pb2
from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.ids import uuid7
from avastack_common.pipeline import InputMode, PipelineSpec


class TurnStatus(StrEnum):
    """回合状态机：从接受到最终完成/打断/失败的生命周期。"""

    ACCEPTED = "ACCEPTED"
    RECOGNIZING = "RECOGNIZING"
    GENERATING = "GENERATING"
    SYNTHESIZING = "SYNTHESIZING"
    PLAYING = "PLAYING"
    COMPLETED = "COMPLETED"
    INTERRUPTED = "INTERRUPTED"
    FAILED = "FAILED"


class OrchestratorEventLog:
    """有界、按会话的事件流，供控制面与媒体面 RPC 共享（FR-022）。"""

    def __init__(self, max_events: int = 512) -> None:
        """初始化：最多保留 max_events 条事件，超出自动丢弃最旧；_next_id 单调递增。"""
        self._events: deque[orchestrator_pb2.OrchestratorEvent] = deque(maxlen=max_events)
        self._next_id = 1
        self._condition = asyncio.Condition()

    async def publish(
        self, event: orchestrator_pb2.OrchestratorEvent
    ) -> orchestrator_pb2.OrchestratorEvent:
        """发布事件：分配事件号与服务器时间戳，唤醒所有订阅者；返回深拷贝。"""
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
        """订阅事件流：从 after_event_id 之后持续产出（有界重放，供 Last-Event-ID 续传）。"""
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
    """单个会话的运行时状态：不可变 PipelineSpec + 回合/代次/历史/幂等记录。"""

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
    """会话状态机：管理全部会话运行态与回合推进、打断、副作用认领、终止。"""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionRuntime] = {}
        self._lock = asyncio.Lock()

    async def start_session(self, runtime: SessionRuntime) -> SessionRuntime:
        """登记会话（幂等）：已存在且 Pipeline 一致时返回既有运行态，否则报冲突。"""
        async with self._lock:
            existing = self._sessions.get(runtime.session_id)
            if existing:
                if existing.pipeline != runtime.pipeline:
                    raise AvaStackError(ErrorCode.ALREADY_EXISTS, "Session PipelineSpec differs")
                return existing
            self._sessions[runtime.session_id] = runtime
        return runtime

    async def get(self, session_id: str) -> SessionRuntime:
        """按会话 ID 取运行态；不存在抛 NOT_FOUND。"""
        runtime = self._sessions.get(session_id)
        if runtime is None:
            raise AvaStackError(ErrorCode.NOT_FOUND, "orchestrator session not found")
        return runtime

    async def accept_text(
        self,
        session_id: str,
        *,
        event_id: str,
        text: str,
    ) -> dict[str, object]:
        """接受文本输入（要求 input_mode=TEXT），开启一个新回合（FR-003 文本链路）。"""
        runtime = await self.get(session_id)
        if runtime.pipeline.input_mode is not InputMode.TEXT:
            raise AvaStackError(ErrorCode.INVALID_REQUEST, "TEXT_INPUT requires input_mode=TEXT")
        return await self._accept_turn(runtime, event_id=event_id, text=text)

    async def accept_transcript(
        self,
        session_id: str,
        *,
        event_id: str,
        text: str,
    ) -> dict[str, object]:
        """接受 ASR 最终转写（要求 input_mode=LIVE_AUDIO），开启一个新回合。"""
        runtime = await self.get(session_id)
        if runtime.pipeline.input_mode is not InputMode.LIVE_AUDIO:
            raise AvaStackError(
                ErrorCode.INVALID_REQUEST, "ASR input requires input_mode=LIVE_AUDIO"
            )
        return await self._accept_turn(runtime, event_id=event_id, text=text)

    async def _accept_turn(
        self, runtime: SessionRuntime, *, event_id: str, text: str
    ) -> dict[str, object]:
        """回合接受：幂等去重、递增代次、取消旧回合并创建新 turn_id。"""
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
        """打断活动回合：取消任务、递增代次并记录幂等结果（FR-008）。"""
        runtime = await self.get(session_id)
        runtime.pipeline.assert_interrupt_supported()
        async with runtime.lock:
            existing = runtime.processed_events.get(event_id)
            if existing:
                return existing
            if runtime.active_turn_id is None:
                raise AvaStackError(ErrorCode.FAILED_PRECONDITION, "no active Turn to interrupt")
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
        """把回合任务绑定到会话（若回合已被替换则取消该任务并返回 False）。"""
        runtime = await self.get(session_id)
        async with runtime.lock:
            if runtime.active_turn_id != turn_id:
                task.cancel()
                return False
            runtime.active_turn_task = task
            return True

    async def claim_side_effect(self, session_id: str, *, event_id: str) -> bool:
        """原子地认领幂等命令的副作用：同一 event_id 只允许驱动下游一次。"""
        runtime = await self.get(session_id)
        async with runtime.lock:
            if event_id in runtime.applied_side_effects:
                return False
            runtime.applied_side_effects.add(event_id)
            return True

    async def complete_turn(self, session_id: str, *, turn_id: str, text: str) -> bool:
        """完成回合：写入助手回复、置 COMPLETED 并清空活动回合。"""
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
        """终止会话：移除运行态并取消活动回合任务（幂等）。"""
        async with self._lock:
            runtime = self._sessions.pop(session_id, None)
        if runtime is None:
            return False
        if runtime.active_turn_task is not None:
            runtime.active_turn_task.cancel()
            await asyncio.gather(runtime.active_turn_task, return_exceptions=True)
        return True