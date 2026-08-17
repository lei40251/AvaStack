from __future__ import annotations

import asyncio
import math
import struct
from dataclasses import dataclass, field
from enum import StrEnum

try:
    from xavatar_common.errors import ErrorCode, XAvatarError
except ImportError:  # pragma: no cover - isolated package smoke tests only

    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        INTERNAL = "INTERNAL"

    class XAvatarError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


TTS_SAMPLE_RATE_HZ = 24_000
TTS_CHANNELS = 1
TTS_FRAME_DURATION_MS = 20
TTS_SAMPLES_PER_FRAME = TTS_SAMPLE_RATE_HZ * TTS_FRAME_DURATION_MS // 1000
TTS_BYTES_PER_FRAME = TTS_SAMPLES_PER_FRAME * 2
TTS_ENCODING = "PCM_S16LE"


@dataclass(frozen=True, slots=True)
class AudioFormat:
    encoding: str = TTS_ENCODING
    sample_rate_hz: int = TTS_SAMPLE_RATE_HZ
    channels: int = TTS_CHANNELS
    frame_duration_ms: int = TTS_FRAME_DURATION_MS

    @property
    def sample_rate(self) -> int:
        return self.sample_rate_hz


@dataclass(frozen=True, slots=True)
class SynthesisRequest:
    synthesis_id: str
    voice_id: str
    text: str
    speaking_rate: float = 1.0
    target_audio_format: AudioFormat = field(default_factory=AudioFormat)
    segment_index: int = 0
    generation: int = 1


@dataclass(frozen=True, slots=True)
class TtsScenario:
    chunk_count: int = 3
    frequency_hz: float = 440.0
    amplitude: float = 0.22
    phase_offset: float = 0.0
    first_chunk_delay_ms: int = 0
    chunk_interval_ms: int = 0
    error_after_chunks: int | None = None
    error_message: str = "scripted TTS failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    @property
    def chunks(self) -> int:
        return self.chunk_count

    def __post_init__(self) -> None:
        if self.chunk_count <= 0:
            raise ValueError("chunk_count must be positive")
        if not 0.0 < self.frequency_hz < TTS_SAMPLE_RATE_HZ / 2:
            raise ValueError("frequency_hz must be within the audible Nyquist range")
        if not 0.0 < self.amplitude <= 1.0:
            raise ValueError("amplitude must be greater than zero and at most one")
        if self.first_chunk_delay_ms < 0 or self.chunk_interval_ms < 0:
            raise ValueError("TTS delays must be non-negative")
        if self.error_after_chunks is not None and self.error_after_chunks < 0:
            raise ValueError("error_after_chunks must be non-negative")


@dataclass(frozen=True, slots=True)
class AudioChunk:
    synthesis_id: str
    sequence: int
    media_timestamp_samples: int
    pcm: bytes
    format: AudioFormat = field(default_factory=AudioFormat)
    end_of_stream: bool = False
    generation: int = 1

    @property
    def audio_format(self) -> AudioFormat:
        return self.format

    @property
    def is_eos(self) -> bool:
        return self.end_of_stream


@dataclass(slots=True)
class _SynthesisState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


class ToneTTS:
    """Generate deterministic PCM chunks for one synthesis request at a time."""

    def __init__(
        self,
        scenario: TtsScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_syntheses: int = 128,
    ) -> None:
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_syntheses <= 0:
            raise ValueError("max_active_syntheses must be positive")
        self.scenario = scenario or TtsScenario()
        self.delay_ms = delay_ms
        self._syntheses: dict[str, _SynthesisState] = {}
        self._max_active_syntheses = max_active_syntheses
        self.emitted_chunks = 0

    async def cancel(self, synthesis_id: str) -> None:
        state = self._syntheses.get(synthesis_id)
        if state is not None:
            state.cancelled.set()

    async def close(self, synthesis_id: str) -> None:
        await self.cancel(synthesis_id)

    def synthesize(
        self,
        request: SynthesisRequest | str,
        *,
        synthesis_id: str | None = None,
        voice_id: str = "test-voice",
        generation: int = 1,
        target_audio_format: AudioFormat | None = None,
    ):
        """Return a cancellable async iterator of :class:`AudioChunk` objects."""

        if isinstance(request, str):
            request = SynthesisRequest(
                synthesis_id=synthesis_id or "synthesis-1",
                voice_id=voice_id,
                text=request,
                target_audio_format=target_audio_format or AudioFormat(),
                generation=generation,
            )
        elif synthesis_id is not None or target_audio_format is not None:
            request = SynthesisRequest(
                synthesis_id=synthesis_id or request.synthesis_id,
                voice_id=request.voice_id,
                text=request.text,
                speaking_rate=request.speaking_rate,
                target_audio_format=target_audio_format or request.target_audio_format,
                segment_index=request.segment_index,
                generation=request.generation,
            )
        return self._synthesize(request)

    stream = synthesize

    async def _synthesize(self, request: SynthesisRequest):
        self._validate_request(request)
        if (
            len(self._syntheses) >= self._max_active_syntheses
            and request.synthesis_id not in self._syntheses
        ):
            raise XAvatarError(ErrorCode.INTERNAL, "TTS mock active synthesis limit reached")
        if request.synthesis_id in self._syntheses:
            raise XAvatarError(
                ErrorCode.INTERNAL,
                f"TTS synthesis {request.synthesis_id!r} is already active",
            )
        state = _SynthesisState()
        self._syntheses[request.synthesis_id] = state
        try:
            await self._delay(self.scenario.first_chunk_delay_ms)
            if state.cancelled.is_set():
                return
            for index in range(self.scenario.chunk_count):
                if (
                    self.scenario.error_after_chunks is not None
                    and index >= self.scenario.error_after_chunks
                ):
                    raise XAvatarError(self.scenario.error_code, self.scenario.error_message)
                if index:
                    await self._delay(self.scenario.chunk_interval_ms)
                if state.cancelled.is_set():
                    return
                sequence = index + 1
                chunk = AudioChunk(
                    synthesis_id=request.synthesis_id,
                    sequence=sequence,
                    media_timestamp_samples=index * TTS_SAMPLES_PER_FRAME,
                    pcm=self._tone_pcm(index),
                    format=AudioFormat(),
                    end_of_stream=index == self.scenario.chunk_count - 1,
                    generation=request.generation,
                )
                self.emitted_chunks += 1
                yield chunk
        finally:
            state.cancelled.set()
            self._syntheses.pop(request.synthesis_id, None)

    @staticmethod
    def _validate_request(request: SynthesisRequest) -> None:
        if not request.synthesis_id:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "synthesis_id must not be empty")
        if not request.voice_id:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "voice_id must not be empty")
        if not request.text or not request.text.strip():
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "TTS text must not be empty")
        if request.generation < 1:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if request.speaking_rate <= 0.0:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "speaking_rate must be positive")
        fmt = request.target_audio_format
        if (
            fmt.encoding.upper() != TTS_ENCODING
            or fmt.sample_rate_hz != TTS_SAMPLE_RATE_HZ
            or fmt.channels != TTS_CHANNELS
            or fmt.frame_duration_ms != TTS_FRAME_DURATION_MS
        ):
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                "TTS output must be 24 kHz mono PCM_S16LE with 20 ms frames",
            )

    async def _delay(self, delay_ms: int) -> None:
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)

    def _tone_pcm(self, chunk_index: int) -> bytes:
        sample_start = chunk_index * TTS_SAMPLES_PER_FRAME
        scale = int(round(self.scenario.amplitude * 32767))
        values = [
            int(
                round(
                    scale
                    * math.sin(
                        self.scenario.phase_offset
                        + 2.0 * math.pi * self.scenario.frequency_hz * sample / TTS_SAMPLE_RATE_HZ
                    )
                )
            )
            for sample in range(sample_start, sample_start + TTS_SAMPLES_PER_FRAME)
        ]
        return struct.pack(f"<{TTS_SAMPLES_PER_FRAME}h", *values)


ToneTts = ToneTTS
ToneTtsModel = ToneTTS
