from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeVar

try:  # The service core remains usable when only the service source is present.
    from xavatar_common.errors import ErrorCode, XAvatarError
except ImportError:  # pragma: no cover - only useful for isolated package smoke tests

    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        INTERNAL = "INTERNAL"

    class XAvatarError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


ASR_SAMPLE_RATE_HZ = 16_000
ASR_CHANNELS = 1
ASR_FRAME_DURATION_MS = 20
ASR_SAMPLES_PER_FRAME = ASR_SAMPLE_RATE_HZ * ASR_FRAME_DURATION_MS // 1000
ASR_BYTES_PER_FRAME = ASR_SAMPLES_PER_FRAME * 2


class AsrEventType(StrEnum):
    SPEECH_START = "SPEECH_START"
    PARTIAL = "ASR_PARTIAL"
    FINAL = "ASR_FINAL"
    SPEECH_END = "SPEECH_END"


class SpeechBoundaryType(StrEnum):
    SPEECH_START = "SPEECH_START"
    SPEECH_END = "SPEECH_END"


@dataclass(frozen=True, slots=True)
class AsrAudioFrame:
    """One normalized ASR input frame.

    `pcm` is required to contain exactly one 20 ms S16LE frame.  Timestamps
    use the 16 kHz sample clock and start at zero for the first frame.
    """

    pcm: bytes
    sequence: int = 1
    media_timestamp_samples: int | None = None
    sample_rate_hz: int = ASR_SAMPLE_RATE_HZ
    channels: int = ASR_CHANNELS
    frame_duration_ms: int = ASR_FRAME_DURATION_MS
    encoding: str = "PCM_S16LE"
    end_of_stream: bool = False

    @property
    def timestamp_samples(self) -> int:
        return 0 if self.media_timestamp_samples is None else self.media_timestamp_samples


@dataclass(frozen=True, slots=True)
class AsrScenario:
    """Deterministic script and fault controls for :class:`ScriptedASR`."""

    partials: tuple[str, ...] = ("你", "你好")
    final: str = "你好"
    utterance_id: str = "utterance-1"
    speech_start_ms: int = 20
    speech_end_ms: int = 140
    partial_delay_ms: int = 0
    final_delay_ms: int = 0
    boundary_delay_ms: int = 0
    # Raise after this many successfully consumed data frames.  `None` means
    # no injected error.  The stream remains deterministic because the error
    # is checked before producing its next event.
    error_after_frames: int | None = None
    error_message: str = "scripted ASR failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    def __post_init__(self) -> None:
        if self.speech_start_ms < 0 or self.speech_end_ms < 0:
            raise ValueError("speech boundary times must be non-negative")
        for value in (
            self.partial_delay_ms,
            self.final_delay_ms,
            self.boundary_delay_ms,
        ):
            if value < 0:
                raise ValueError("delays must be non-negative")
        if self.error_after_frames is not None and self.error_after_frames < 0:
            raise ValueError("error_after_frames must be non-negative")


@dataclass(frozen=True, slots=True)
class AsrEvent:
    """Transport-independent ASR output event."""

    event_type: AsrEventType
    utterance_id: str
    revision: int
    text: str = ""
    confidence: float = 1.0
    at_ms: int | None = None
    generation: int = 1

    @property
    def kind(self) -> AsrEventType:
        return self.event_type

    @property
    def type(self) -> AsrEventType:
        return self.event_type

    @property
    def is_final(self) -> bool:
        return self.event_type is AsrEventType.FINAL

    @property
    def is_partial(self) -> bool:
        return self.event_type is AsrEventType.PARTIAL

    @property
    def speech_boundary(self) -> SpeechBoundaryType | None:
        if self.event_type is AsrEventType.SPEECH_START:
            return SpeechBoundaryType.SPEECH_START
        if self.event_type is AsrEventType.SPEECH_END:
            return SpeechBoundaryType.SPEECH_END
        return None


_FrameInput = TypeVar("_FrameInput")


@dataclass(slots=True)
class _StreamState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    consumed_frames: int = 0


class ScriptedASR:
    """A deterministic pull-based ASR stream.

    The model emits one speech start for the stream, scripted partials as
    frames become available, and exactly one final plus one speech end when
    the source ends.  It accepts either an async iterable or a regular finite
    iterable, which is convenient for unit tests and future adapters.
    """

    def __init__(
        self,
        scenario: AsrScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_streams: int = 128,
    ) -> None:
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_streams <= 0:
            raise ValueError("max_active_streams must be positive")
        self.scenario = scenario or AsrScenario()
        self.delay_ms = delay_ms
        self._streams: dict[str, _StreamState] = {}
        self._max_active_streams = max_active_streams
        self.emitted_events = 0

    async def cancel(self, stream_id: str) -> None:
        """Cancel a stream; subsequent and delayed events are suppressed."""

        state = self._streams.get(stream_id)
        if state is not None:
            state.cancelled.set()

    async def close(self, stream_id: str) -> None:
        await self.cancel(stream_id)

    def recognize(
        self,
        frames: AsyncIterable[AsrAudioFrame | bytes] | Iterable[AsrAudioFrame | bytes],
        *,
        stream_id: str = "asr-stream-1",
        generation: int = 1,
        language: str = "",
    ) -> AsyncIterator[AsrEvent]:
        """Return a cancellable async iterator for one recognition stream."""

        del language  # Language selection belongs to the future transport adapter.
        return self._recognize(frames, stream_id=stream_id, generation=generation)

    # Common adapter spelling used by callers that treat all model mocks as
    # streams.  Keeping this an alias avoids another implementation path.
    stream = recognize

    async def _recognize(
        self,
        frames: AsyncIterable[AsrAudioFrame | bytes] | Iterable[AsrAudioFrame | bytes],
        *,
        stream_id: str,
        generation: int,
    ) -> AsyncIterator[AsrEvent]:
        if not stream_id:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "stream_id must not be empty")
        if generation < 1:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if len(self._streams) >= self._max_active_streams and stream_id not in self._streams:
            raise XAvatarError(ErrorCode.INTERNAL, "ASR mock active stream limit reached")
        if stream_id in self._streams:
            raise XAvatarError(ErrorCode.INTERNAL, f"ASR stream {stream_id!r} is already active")

        state = _StreamState()
        self._streams[stream_id] = state
        revision = 0
        partial_index = 0
        emitted_start = False
        try:
            async for raw_frame in self._iterate(frames):
                frame = self._coerce_frame(raw_frame, state.consumed_frames + 1)
                if state.cancelled.is_set():
                    return
                state.consumed_frames += 1
                if self.scenario.error_after_frames is not None and (
                    state.consumed_frames > self.scenario.error_after_frames
                ):
                    raise XAvatarError(self.scenario.error_code, self.scenario.error_message)
                if not emitted_start:
                    await self._delay(self.scenario.boundary_delay_ms)
                    if state.cancelled.is_set():
                        return
                    revision += 1
                    event = AsrEvent(
                        AsrEventType.SPEECH_START,
                        self.scenario.utterance_id,
                        revision,
                        at_ms=self.scenario.speech_start_ms,
                        generation=generation,
                    )
                    emitted_start = True
                    self.emitted_events += 1
                    yield event

                # A script can emit at most one partial per consumed frame;
                # remaining partials are flushed at stream end.
                if partial_index < len(self.scenario.partials):
                    await self._delay(self.scenario.partial_delay_ms)
                    if state.cancelled.is_set():
                        return
                    revision += 1
                    event = AsrEvent(
                        AsrEventType.PARTIAL,
                        self.scenario.utterance_id,
                        revision,
                        text=self.scenario.partials[partial_index],
                        generation=generation,
                    )
                    partial_index += 1
                    self.emitted_events += 1
                    yield event
                if frame.end_of_stream:
                    break

            if state.cancelled.is_set():
                return
            if not emitted_start:
                # An empty stream has no speech and therefore no final.  This
                # mirrors VAD behaviour and prevents a fake utterance.
                return
            while partial_index < len(self.scenario.partials):
                await self._delay(self.scenario.partial_delay_ms)
                if state.cancelled.is_set():
                    return
                revision += 1
                event = AsrEvent(
                    AsrEventType.PARTIAL,
                    self.scenario.utterance_id,
                    revision,
                    text=self.scenario.partials[partial_index],
                    generation=generation,
                )
                partial_index += 1
                self.emitted_events += 1
                yield event

            await self._delay(self.scenario.final_delay_ms)
            if state.cancelled.is_set():
                return
            revision += 1
            final_event = AsrEvent(
                AsrEventType.FINAL,
                self.scenario.utterance_id,
                revision,
                text=self.scenario.final,
                generation=generation,
            )
            self.emitted_events += 1
            yield final_event

            await self._delay(self.scenario.boundary_delay_ms)
            if state.cancelled.is_set():
                return
            revision += 1
            end_event = AsrEvent(
                AsrEventType.SPEECH_END,
                self.scenario.utterance_id,
                revision,
                at_ms=self.scenario.speech_end_ms,
                generation=generation,
            )
            self.emitted_events += 1
            yield end_event
        finally:
            # A generator closed by the consumer is cancellation, too.  The
            # state is removed only after the generator has no path left that
            # could publish a late event.
            state.cancelled.set()
            self._streams.pop(stream_id, None)

    async def _delay(self, delay_ms: int) -> None:
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)

    @staticmethod
    async def _iterate(
        frames: AsyncIterable[_FrameInput] | Iterable[_FrameInput],
    ) -> AsyncIterator[_FrameInput]:
        if hasattr(frames, "__aiter__"):
            async for frame in frames:  # type: ignore[union-attr]
                yield frame
            return
        for frame in frames:  # type: ignore[union-attr]
            yield frame
            # Yield control even for a synchronous test iterable so cancellation
            # has a chance to be observed between frames.
            await asyncio.sleep(0)

    @staticmethod
    def _coerce_frame(raw: AsrAudioFrame | bytes, expected_sequence: int) -> AsrAudioFrame:
        if isinstance(raw, (bytes, bytearray, memoryview)):
            frame = AsrAudioFrame(bytes(raw), sequence=expected_sequence)
        else:
            frame = raw
        if not isinstance(frame, AsrAudioFrame):
            # Structural compatibility for a future adapter's plain frame
            # object, while retaining strict validation at this boundary.
            try:
                frame = AsrAudioFrame(
                    bytes(frame.pcm),
                    sequence=int(frame.sequence),
                    media_timestamp_samples=getattr(frame, "media_timestamp_samples", None),
                    sample_rate_hz=int(frame.sample_rate_hz),
                    channels=int(frame.channels),
                    frame_duration_ms=int(frame.frame_duration_ms),
                    encoding=str(frame.encoding),
                    end_of_stream=bool(getattr(frame, "end_of_stream", False)),
                )
            except (AttributeError, TypeError, ValueError) as exc:
                raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "invalid ASR audio frame") from exc
        if frame.sequence != expected_sequence:
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                "ASR sequence must be contiguous: "
                f"expected {expected_sequence}, got {frame.sequence}",
            )
        if (
            frame.sample_rate_hz != ASR_SAMPLE_RATE_HZ
            or frame.channels != ASR_CHANNELS
            or frame.frame_duration_ms != ASR_FRAME_DURATION_MS
            or frame.encoding.upper() != "PCM_S16LE"
            or len(frame.pcm) != ASR_BYTES_PER_FRAME
        ):
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                "ASR input must be 16 kHz mono PCM_S16LE with 20 ms frames",
            )
        expected_timestamp = (expected_sequence - 1) * ASR_SAMPLES_PER_FRAME
        if (
            frame.media_timestamp_samples is not None
            and frame.media_timestamp_samples != expected_timestamp
        ):
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                "ASR media_timestamp_samples must be continuous",
            )
        # Force the bytes through struct once so malformed buffer-like input
        # cannot pass silently.  S16LE unpacking is deterministic and cheap.
        try:
            struct.unpack("<320h", frame.pcm)
        except struct.error as exc:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "invalid PCM_S16LE frame") from exc
        return frame


AsrFrame = AsrAudioFrame
AudioFrame = AsrAudioFrame
ScriptedAsr = ScriptedASR
ScriptedAsrModel = ScriptedASR
