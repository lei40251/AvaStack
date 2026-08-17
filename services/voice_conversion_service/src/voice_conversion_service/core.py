from __future__ import annotations

import asyncio
import math
import struct
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TypeVar

try:
    from xavatar_common.errors import ErrorCode, XAvatarError
except ImportError:  # pragma: no cover - isolated package smoke tests only

    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        MODEL_NOT_SUPPORTED = "MODEL_NOT_SUPPORTED"
        INTERNAL = "INTERNAL"

    class XAvatarError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


INPUT_SAMPLE_RATE_HZ = 16_000
OUTPUT_SAMPLE_RATE_HZ = 24_000
CHANNELS = 1
FRAME_DURATION_MS = 20
INPUT_SAMPLES_PER_FRAME = INPUT_SAMPLE_RATE_HZ * FRAME_DURATION_MS // 1000
OUTPUT_SAMPLES_PER_FRAME = OUTPUT_SAMPLE_RATE_HZ * FRAME_DURATION_MS // 1000
INPUT_BYTES_PER_FRAME = INPUT_SAMPLES_PER_FRAME * 2
OUTPUT_BYTES_PER_FRAME = OUTPUT_SAMPLES_PER_FRAME * 2
ENCODING = "PCM_S16LE"


@dataclass(frozen=True, slots=True)
class AudioFormat:
    encoding: str = ENCODING
    sample_rate_hz: int = OUTPUT_SAMPLE_RATE_HZ
    channels: int = CHANNELS
    frame_duration_ms: int = FRAME_DURATION_MS

    @property
    def sample_rate(self) -> int:
        return self.sample_rate_hz


@dataclass(frozen=True, slots=True)
class VoiceConversionAudioFrame:
    pcm: bytes
    sequence: int = 1
    media_timestamp_samples: int | None = None
    sample_rate_hz: int = INPUT_SAMPLE_RATE_HZ
    channels: int = CHANNELS
    frame_duration_ms: int = FRAME_DURATION_MS
    encoding: str = ENCODING
    end_of_stream: bool = False

    @property
    def timestamp_samples(self) -> int:
        return 0 if self.media_timestamp_samples is None else self.media_timestamp_samples


@dataclass(frozen=True, slots=True)
class VoiceConversionStart:
    voice_stream_id: str
    voice_conversion_profile_id: str = "test"
    input_format: AudioFormat = field(
        default_factory=lambda: AudioFormat(
            encoding=ENCODING,
            sample_rate_hz=INPUT_SAMPLE_RATE_HZ,
            channels=CHANNELS,
            frame_duration_ms=FRAME_DURATION_MS,
        )
    )
    output_format: AudioFormat = field(default_factory=AudioFormat)
    generation: int = 1


@dataclass(frozen=True, slots=True)
class VoiceConversionScenario:
    supported_profiles: tuple[str, ...] = ("test", "test-robot", "default")
    gain: float = 0.82
    marker_level: int = 777
    marker_hz: float = 777.0
    first_chunk_delay_ms: int = 0
    chunk_interval_ms: int = 0
    error_after_frames: int | None = None
    error_message: str = "scripted voice conversion failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    def __post_init__(self) -> None:
        if not self.supported_profiles:
            raise ValueError("at least one VC profile must be supported")
        if not 0.0 < self.gain <= 2.0:
            raise ValueError("gain must be greater than zero and at most two")
        if not 0 <= self.marker_level <= 32_767:
            raise ValueError("marker_level must fit in a signed PCM sample")
        if not 0.0 < self.marker_hz < OUTPUT_SAMPLE_RATE_HZ / 2:
            raise ValueError("marker_hz must be within the output Nyquist range")
        if self.first_chunk_delay_ms < 0 or self.chunk_interval_ms < 0:
            raise ValueError("VC delays must be non-negative")
        if self.error_after_frames is not None and self.error_after_frames < 0:
            raise ValueError("error_after_frames must be non-negative")


@dataclass(frozen=True, slots=True)
class AudioChunk:
    voice_stream_id: str
    sequence: int
    media_timestamp_samples: int
    pcm: bytes
    format: AudioFormat = field(default_factory=AudioFormat)
    end_of_stream: bool = False
    generation: int = 1

    @property
    def stream_id(self) -> str:
        return self.voice_stream_id

    @property
    def audio_format(self) -> AudioFormat:
        return self.format

    @property
    def is_eos(self) -> bool:
        return self.end_of_stream


@dataclass(slots=True)
class _VoiceStreamState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


_FrameInput = TypeVar("_FrameInput")


class ScriptedVoiceConversion:
    """Stateful deterministic 16 kHz to 24 kHz PCM converter."""

    def __init__(
        self,
        scenario: VoiceConversionScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_streams: int = 128,
    ) -> None:
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_streams <= 0:
            raise ValueError("max_active_streams must be positive")
        self.scenario = scenario or VoiceConversionScenario()
        self.delay_ms = delay_ms
        self._streams: dict[str, _VoiceStreamState] = {}
        self._max_active_streams = max_active_streams
        self.emitted_chunks = 0

    async def cancel(self, voice_stream_id: str) -> None:
        state = self._streams.get(voice_stream_id)
        if state is not None:
            state.cancelled.set()

    async def close(self, voice_stream_id: str) -> None:
        await self.cancel(voice_stream_id)

    def convert(
        self,
        frames: AsyncIterable[VoiceConversionAudioFrame | bytes]
        | Iterable[VoiceConversionAudioFrame | bytes],
        *,
        voice_stream_id: str = "voice-stream-1",
        profile_id: str = "test",
        generation: int = 1,
        start: VoiceConversionStart | None = None,
        voice_conversion_profile_id: str | None = None,
        input_format: AudioFormat | None = None,
        output_format: AudioFormat | None = None,
    ):
        """Return a pull-based async iterator of converted PCM chunks."""

        if voice_conversion_profile_id is not None:
            if profile_id != "test" and profile_id != voice_conversion_profile_id:
                raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "VC profile id conflicts")
            profile_id = voice_conversion_profile_id
        if start is not None:
            if voice_stream_id != "voice-stream-1" and voice_stream_id != start.voice_stream_id:
                raise XAvatarError(
                    ErrorCode.INVALID_ARGUMENT,
                    "voice stream id conflicts with start",
                )
            voice_stream_id = start.voice_stream_id
            profile_id = start.voice_conversion_profile_id
            generation = start.generation
            self._validate_format(start.input_format, INPUT_SAMPLE_RATE_HZ, "input")
            self._validate_format(start.output_format, OUTPUT_SAMPLE_RATE_HZ, "output")
        else:
            if input_format is not None:
                self._validate_format(input_format, INPUT_SAMPLE_RATE_HZ, "input")
            if output_format is not None:
                self._validate_format(output_format, OUTPUT_SAMPLE_RATE_HZ, "output")
        return self._convert(
            frames,
            voice_stream_id=voice_stream_id,
            profile_id=profile_id,
            generation=generation,
        )

    stream = convert

    async def _convert(
        self,
        frames: AsyncIterable[VoiceConversionAudioFrame | bytes]
        | Iterable[VoiceConversionAudioFrame | bytes],
        *,
        voice_stream_id: str,
        profile_id: str,
        generation: int,
    ):
        if not voice_stream_id:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "voice_stream_id must not be empty")
        if generation < 1:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if profile_id not in self.scenario.supported_profiles:
            raise XAvatarError(
                ErrorCode.MODEL_NOT_SUPPORTED,
                f"voice conversion profile {profile_id!r} is not supported",
            )
        if len(self._streams) >= self._max_active_streams and voice_stream_id not in self._streams:
            raise XAvatarError(ErrorCode.INTERNAL, "VC mock active stream limit reached")
        if voice_stream_id in self._streams:
            raise XAvatarError(
                ErrorCode.INTERNAL,
                f"VC stream {voice_stream_id!r} is already active",
            )
        state = _VoiceStreamState()
        self._streams[voice_stream_id] = state
        pending: AudioChunk | None = None
        frame_count = 0
        try:
            await self._delay(self.scenario.first_chunk_delay_ms)
            if state.cancelled.is_set():
                return
            async for raw_frame in self._iterate(frames):
                if state.cancelled.is_set():
                    return
                frame = self._coerce_frame(raw_frame, frame_count + 1)
                frame_count += 1
                if (
                    self.scenario.error_after_frames is not None
                    and frame_count > self.scenario.error_after_frames
                ):
                    raise XAvatarError(self.scenario.error_code, self.scenario.error_message)
                converted = AudioChunk(
                    voice_stream_id=voice_stream_id,
                    sequence=frame_count,
                    media_timestamp_samples=(frame_count - 1) * OUTPUT_SAMPLES_PER_FRAME,
                    pcm=self._convert_pcm(frame.pcm, frame_count - 1),
                    format=AudioFormat(),
                    end_of_stream=False,
                    generation=generation,
                )
                if pending is not None:
                    await self._delay(self.scenario.chunk_interval_ms)
                    if state.cancelled.is_set():
                        return
                    self.emitted_chunks += 1
                    yield pending
                pending = converted
                if frame.end_of_stream:
                    pending = replace(pending, end_of_stream=True)
                    await self._delay(self.scenario.chunk_interval_ms if frame_count > 1 else 0)
                    if state.cancelled.is_set():
                        return
                    self.emitted_chunks += 1
                    yield pending
                    pending = None
                    break

            if state.cancelled.is_set():
                return
            if pending is not None:
                # One-frame look-ahead lets an exhausted source mark exactly
                # its final output chunk as EOS without buffering the stream.
                pending = replace(pending, end_of_stream=True)
                await self._delay(self.scenario.chunk_interval_ms if frame_count > 1 else 0)
                if state.cancelled.is_set():
                    return
                self.emitted_chunks += 1
                yield pending
        finally:
            state.cancelled.set()
            self._streams.pop(voice_stream_id, None)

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
            await asyncio.sleep(0)

    @staticmethod
    def _validate_format(audio_format: AudioFormat, sample_rate_hz: int, label: str) -> None:
        if (
            audio_format.encoding.upper() != ENCODING
            or audio_format.sample_rate_hz != sample_rate_hz
            or audio_format.channels != CHANNELS
            or audio_format.frame_duration_ms != FRAME_DURATION_MS
        ):
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                f"VC {label} format must be {sample_rate_hz} Hz mono PCM_S16LE with 20 ms frames",
            )

    @classmethod
    def _coerce_frame(
        cls,
        raw: VoiceConversionAudioFrame | bytes,
        expected_sequence: int,
    ) -> VoiceConversionAudioFrame:
        if isinstance(raw, (bytes, bytearray, memoryview)):
            frame = VoiceConversionAudioFrame(bytes(raw), sequence=expected_sequence)
        else:
            frame = raw
        if not isinstance(frame, VoiceConversionAudioFrame):
            try:
                source_format = getattr(frame, "format", None)

                def frame_value(name: str) -> object:
                    value = getattr(frame, name, None)
                    if value is not None:
                        return value
                    if source_format is None:
                        raise AttributeError(name)
                    return getattr(source_format, name)

                frame = VoiceConversionAudioFrame(
                    bytes(frame.pcm),
                    sequence=int(frame.sequence),
                    media_timestamp_samples=getattr(frame, "media_timestamp_samples", None),
                    sample_rate_hz=int(frame_value("sample_rate_hz")),
                    channels=int(frame_value("channels")),
                    frame_duration_ms=int(frame_value("frame_duration_ms")),
                    encoding=str(frame_value("encoding")),
                    end_of_stream=bool(getattr(frame, "end_of_stream", False)),
                )
            except (AttributeError, TypeError, ValueError) as exc:
                raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "invalid VC audio frame") from exc
        if frame.sequence != expected_sequence:
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                "VC sequence must be contiguous: "
                f"expected {expected_sequence}, got {frame.sequence}",
            )
        cls._validate_format(
            AudioFormat(
                encoding=frame.encoding,
                sample_rate_hz=frame.sample_rate_hz,
                channels=frame.channels,
                frame_duration_ms=frame.frame_duration_ms,
            ),
            INPUT_SAMPLE_RATE_HZ,
            "input",
        )
        if len(frame.pcm) != INPUT_BYTES_PER_FRAME:
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT,
                "VC input PCM must contain exactly 20 ms",
            )
        expected_timestamp = (expected_sequence - 1) * INPUT_SAMPLES_PER_FRAME
        if (
            frame.media_timestamp_samples is not None
            and frame.media_timestamp_samples != expected_timestamp
        ):
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "VC input timebase must be continuous")
        try:
            struct.unpack(f"<{INPUT_SAMPLES_PER_FRAME}h", frame.pcm)
        except struct.error as exc:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "invalid VC PCM_S16LE frame") from exc
        return frame

    def _convert_pcm(self, pcm: bytes, frame_index: int) -> bytes:
        source = struct.unpack(f"<{INPUT_SAMPLES_PER_FRAME}h", pcm)
        output: list[int] = []
        for offset in range(OUTPUT_SAMPLES_PER_FRAME):
            # 16 kHz -> 24 kHz linear interpolation on each independent frame;
            # because all frames are exactly 20 ms this preserves the output
            # media timebase while keeping this mock deterministic.
            position = offset * (INPUT_SAMPLES_PER_FRAME - 1) / (OUTPUT_SAMPLES_PER_FRAME - 1)
            left = int(position)
            right = min(left + 1, INPUT_SAMPLES_PER_FRAME - 1)
            fraction = position - left
            value = source[left] + (source[right] - source[left]) * fraction
            marker_phase = (
                2.0
                * 3.141592653589793
                * self.scenario.marker_hz
                * (frame_index * OUTPUT_SAMPLES_PER_FRAME + offset)
                / OUTPUT_SAMPLE_RATE_HZ
            )
            marker = round(self.scenario.marker_level * math.sin(marker_phase))
            transformed = round(value * self.scenario.gain + marker)
            output.append(max(-32768, min(32767, transformed)))
        return struct.pack(f"<{OUTPUT_SAMPLES_PER_FRAME}h", *output)


AudioFrame = VoiceConversionAudioFrame
ScriptedVoiceConverter = ScriptedVoiceConversion
ScriptedVoiceConversionModel = ScriptedVoiceConversion
