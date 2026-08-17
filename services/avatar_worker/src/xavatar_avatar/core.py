from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.pipeline import PipelineSpec, SpeechOutputMode


class ActionSourcePriority(IntEnum):
    IDLE = 10
    AUDIO = 20
    TEXT = 30
    API = 40
    SYSTEM = 50


class ActionStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True, slots=True)
class AvatarAction:
    action_id: str
    channel: str
    name: str
    source: str
    priority: int
    start_at_media_timestamp_samples: int = 0
    duration_ms: int = 300


@dataclass(slots=True)
class AvatarSession:
    session_id: str
    pipeline: PipelineSpec
    generation: int = 1
    last_audio_sequence: int = 0
    audio_source: str | None = None
    actions: dict[str, ActionStatus] = field(default_factory=dict)
    channel_actions: dict[str, AvatarAction] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class TestAvatarEngine:
    capabilities = frozenset(
        {"lip_sync", "gesture", "expression", "gaze", "posture", "audio_reactive", "text_semantic"}
    )

    def frame_marker(self, *, source: str, sequence: int, generation: int) -> str:
        return f"test-avatar:{source}:seq={sequence}:gen={generation}"


class AvatarState:
    SUPPORTED_ACTIONS = {
        "gesture": frozenset({"wave"}),
        "expression": frozenset({"smile", "neutral"}),
        "gaze": frozenset({"camera"}),
        "posture": frozenset({"upright"}),
    }

    def __init__(self, engine: TestAvatarEngine | None = None) -> None:
        self.engine = engine or TestAvatarEngine()
        self._sessions: dict[str, AvatarSession] = {}
        self._lock = asyncio.Lock()

    async def create(self, session_id: str, pipeline: PipelineSpec) -> AvatarSession:
        async with self._lock:
            existing = self._sessions.get(session_id)
            if existing:
                if existing.pipeline != pipeline:
                    raise XAvatarError(ErrorCode.ALREADY_EXISTS, "Avatar Session Pipeline differs")
                return existing
            session = AvatarSession(session_id=session_id, pipeline=pipeline)
            self._sessions[session_id] = session
            return session

    async def get(self, session_id: str) -> AvatarSession:
        return self._require(session_id)

    async def drive_audio(
        self,
        session_id: str,
        *,
        source: str,
        generation: int,
        sequence: int,
        pcm: bytes,
    ) -> str | None:
        session = self._require(session_id)
        expected = {
            SpeechOutputMode.PASSTHROUGH: "PASSTHROUGH",
            SpeechOutputMode.VOICE_CONVERSION: "VOICE_CONVERSION",
            SpeechOutputMode.TTS: "TTS",
        }[session.pipeline.speech_output_mode]
        if source != expected:
            raise XAvatarError(
                ErrorCode.FAILED_PRECONDITION, "audio driver source violates PipelineSpec"
            )
        if generation < session.generation:
            return None
        async with session.lock:
            if generation > session.generation:
                session.generation = generation
                session.last_audio_sequence = 0
            if sequence != session.last_audio_sequence + 1:
                raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "audio sequence is not contiguous")
            if not pcm:
                raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "PCM payload is empty")
            session.audio_source = source
            session.last_audio_sequence = sequence
            return self.engine.frame_marker(source=source, sequence=sequence, generation=generation)

    async def interrupt(self, session_id: str, generation: int) -> None:
        session = self._require(session_id)
        async with session.lock:
            if generation <= session.generation:
                return
            session.generation = generation
            session.last_audio_sequence = 0

    async def submit_action(self, session_id: str, action: AvatarAction) -> ActionStatus:
        session = self._require(session_id)
        async with session.lock:
            existing = session.actions.get(action.action_id)
            if existing:
                return existing
            supported = self.SUPPORTED_ACTIONS.get(action.channel)
            if supported is None or action.name not in supported:
                raise XAvatarError(
                    ErrorCode.UNSUPPORTED_ACTION,
                    f"action {action.channel}/{action.name} is not supported by the test engine",
                )
            current = session.channel_actions.get(action.channel)
            if current and action.priority < current.priority:
                session.actions[action.action_id] = ActionStatus.REJECTED
                return ActionStatus.REJECTED
            session.channel_actions[action.channel] = action
            session.actions[action.action_id] = ActionStatus.ACCEPTED
            return ActionStatus.ACCEPTED

    async def complete_action(self, session_id: str, action_id: str) -> ActionStatus:
        session = self._require(session_id)
        async with session.lock:
            current = session.actions.get(action_id)
            if current is None:
                raise XAvatarError(ErrorCode.NOT_FOUND, "Avatar action not found")
            if current is ActionStatus.ACCEPTED:
                session.actions[action_id] = ActionStatus.COMPLETED
                return ActionStatus.COMPLETED
            return current

    async def close(self, session_id: str) -> bool:
        async with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def _require(self, session_id: str) -> AvatarSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise XAvatarError(ErrorCode.NOT_FOUND, "Avatar Session not found")
        return session
