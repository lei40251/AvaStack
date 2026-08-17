from __future__ import annotations

import asyncio
import os
import struct
from pathlib import Path

import grpc
from xavatar.v1 import asr_pb2, asr_pb2_grpc, common_pb2
from xavatar_common.config import load_config
from xavatar_common.grpc_runtime import serve_grpc

from .core import ASR_BYTES_PER_FRAME, ASR_SAMPLES_PER_FRAME, ScriptedASR

SILENCE_FRAMES_TO_FINAL = 5
SPEECH_PEAK_THRESHOLD = 256


class AsrServicer(asr_pb2_grpc.AsrServiceServicer):
    """Long-lived deterministic ASR stream with mock VAD and repeatable utterances."""

    def __init__(self, model: ScriptedASR | None = None) -> None:
        self.model = model or ScriptedASR()

    async def Recognize(self, request_iterator, context):  # noqa: N802
        iterator = request_iterator.__aiter__()
        try:
            first = await anext(iterator)
        except StopAsyncIteration:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "ASR start message is required")
        if first.WhichOneof("message") != "start":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "ASR start must be first")
        start = first.start
        try:
            _validate_format(start.audio_format)
        except ValueError as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))

        utterance_index = 0
        utterance_id = ""
        revision = 0
        partial_index = 0
        speech_active = False
        silence_frames = 0
        saw_audio = False
        expected_sequence = 1
        expected_timestamp = 0

        async def begin_utterance():
            nonlocal utterance_index, utterance_id, revision, partial_index, speech_active
            utterance_index += 1
            utterance_id = f"{start.stream_id}:utterance-{utterance_index}"
            revision = 1
            partial_index = 0
            speech_active = True
            return _boundary(
                start.context,
                utterance_id,
                revision,
                asr_pb2.SpeechBoundary.SPEECH_START,
                0,
            )

        async def finish_utterance():
            nonlocal revision, partial_index, speech_active, silence_frames
            events: list[asr_pb2.AsrStreamEvent] = []
            while partial_index < len(self.model.scenario.partials):
                revision += 1
                events.append(
                    _transcript(
                        start.context,
                        utterance_id,
                        revision,
                        self.model.scenario.partials[partial_index],
                        is_final=False,
                    )
                )
                partial_index += 1
            revision += 1
            events.append(
                _transcript(
                    start.context,
                    utterance_id,
                    revision,
                    self.model.scenario.final,
                    is_final=True,
                )
            )
            revision += 1
            events.append(
                _boundary(
                    start.context,
                    utterance_id,
                    revision,
                    asr_pb2.SpeechBoundary.SPEECH_END,
                    self.model.scenario.speech_end_ms,
                )
            )
            speech_active = False
            silence_frames = 0
            return events

        async for request in iterator:
            kind = request.WhichOneof("message")
            if kind == "start":
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "duplicate ASR start")
            if kind == "control":
                if request.control.type == asr_pb2.AsrControl.CANCEL:
                    return
                if request.control.type == asr_pb2.AsrControl.END_OF_STREAM:
                    if not speech_active and saw_audio and utterance_index == 0:
                        yield await begin_utterance()
                    if speech_active:
                        for event in await finish_utterance():
                            yield event
                    return
                continue
            if kind != "audio":
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "ASR audio is required")
            chunk = request.audio
            try:
                _validate_chunk(chunk, expected_sequence, expected_timestamp)
            except ValueError as error:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
            expected_sequence += 1
            expected_timestamp += ASR_SAMPLES_PER_FRAME
            saw_audio = True
            is_speech = _peak(chunk.pcm) >= SPEECH_PEAK_THRESHOLD
            if is_speech:
                silence_frames = 0
                if not speech_active:
                    yield await begin_utterance()
                if partial_index < len(self.model.scenario.partials):
                    revision += 1
                    yield _transcript(
                        start.context,
                        utterance_id,
                        revision,
                        self.model.scenario.partials[partial_index],
                        is_final=False,
                    )
                    partial_index += 1
            elif speech_active:
                silence_frames += 1
                if silence_frames >= SILENCE_FRAMES_TO_FINAL:
                    for event in await finish_utterance():
                        yield event

        if not speech_active and saw_audio and utterance_index == 0:
            yield await begin_utterance()
        if speech_active:
            for event in await finish_utterance():
                yield event


def _validate_format(fmt: common_pb2.AudioFormat) -> None:
    if (
        fmt.encoding != common_pb2.AudioFormat.PCM_S16LE
        or fmt.sample_rate_hz != 16_000
        or fmt.channels != 1
        or fmt.frame_duration_ms != 20
    ):
        raise ValueError("ASR input must be 16 kHz mono PCM_S16LE with 20 ms frames")


def _validate_chunk(chunk: common_pb2.AudioChunk, sequence: int, timestamp: int) -> None:
    _validate_format(chunk.format)
    if len(chunk.pcm) != ASR_BYTES_PER_FRAME:
        raise ValueError("ASR PCM frame must contain exactly 20 ms")
    if chunk.sequence != sequence:
        raise ValueError(f"ASR sequence must be contiguous: expected {sequence}")
    if chunk.media_timestamp_samples != timestamp:
        raise ValueError("ASR media timestamp must be continuous")


def _peak(pcm: bytes) -> int:
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    return max((abs(value) for value in samples), default=0)


def _transcript(context, utterance_id: str, revision: int, text: str, *, is_final: bool):
    return asr_pb2.AsrStreamEvent(
        context=context,
        utterance_id=utterance_id,
        revision=revision,
        transcript=asr_pb2.Transcript(text=text, is_final=is_final, confidence=1.0),
    )


def _boundary(context, utterance_id: str, revision: int, kind: int, at_ms: int):
    return asr_pb2.AsrStreamEvent(
        context=context,
        utterance_id=utterance_id,
        revision=revision,
        speech_boundary=asr_pb2.SpeechBoundary(type=kind, at_ms=at_ms),
    )


async def main() -> None:
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("XAVATAR_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    servicer = AsrServicer()

    def register(server: grpc.aio.Server) -> None:
        asr_pb2_grpc.add_AsrServiceServicer_to_server(servicer, server)

    await serve_grpc(
        bind=os.environ.get("XAVATAR_BIND", config.scheduler.bindings.asr),
        service_name="xavatar.v1.AsrService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())
