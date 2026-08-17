from __future__ import annotations

import asyncio
import os
from pathlib import Path

import grpc
from xavatar.v1 import common_pb2, voice_conversion_pb2, voice_conversion_pb2_grpc
from xavatar_common.config import load_config
from xavatar_common.grpc_runtime import serve_grpc

from .core import (
    AudioFormat,
    ScriptedVoiceConversion,
    VoiceConversionAudioFrame,
    VoiceConversionStart,
)


class VoiceConversionServicer(voice_conversion_pb2_grpc.VoiceConversionServiceServicer):
    def __init__(self, model: ScriptedVoiceConversion | None = None) -> None:
        self.model = model or ScriptedVoiceConversion()

    async def Convert(self, request_iterator, context):  # noqa: N802
        iterator = request_iterator.__aiter__()
        try:
            first = await anext(iterator)
        except StopAsyncIteration:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "VC start message is required")
        if first.WhichOneof("payload") != "start":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "VC start must be first")
        start = first.start

        async def frames():
            pending = None
            async for request in iterator:
                kind = request.WhichOneof("payload")
                if kind == "audio":
                    if pending is not None:
                        yield _frame(pending)
                    pending = request.audio
                elif kind == "control":
                    if request.control.type == voice_conversion_pb2.VoiceConversionControl.CANCEL:
                        await self.model.cancel(start.voice_stream_id)
                        return
                    if (
                        request.control.type
                        == voice_conversion_pb2.VoiceConversionControl.END_OF_STREAM
                    ):
                        if pending is not None:
                            yield _frame(pending, end_of_stream=True)
                        return
                elif kind == "start":
                    await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "duplicate VC start")
            if pending is not None:
                yield _frame(pending, end_of_stream=True)

        async for chunk in self.model.convert(
            frames(),
            start=VoiceConversionStart(
                voice_stream_id=start.voice_stream_id,
                voice_conversion_profile_id=start.voice_conversion_profile_id,
                input_format=_format(start.input_format),
                output_format=_format(start.output_format),
                generation=start.context.generation or 1,
            ),
        ):
            yield common_pb2.AudioChunk(
                context=start.context,
                stream_id=chunk.voice_stream_id,
                sequence=chunk.sequence,
                media_timestamp_samples=chunk.media_timestamp_samples,
                format=common_pb2.AudioFormat(
                    encoding=common_pb2.AudioFormat.PCM_S16LE,
                    sample_rate_hz=chunk.format.sample_rate_hz,
                    channels=chunk.format.channels,
                    frame_duration_ms=chunk.format.frame_duration_ms,
                ),
                pcm=chunk.pcm,
                end_of_stream=chunk.end_of_stream,
            )


def _format(fmt: common_pb2.AudioFormat) -> AudioFormat:
    return AudioFormat(
        encoding=common_pb2.AudioFormat.Encoding.Name(fmt.encoding),
        sample_rate_hz=fmt.sample_rate_hz,
        channels=fmt.channels,
        frame_duration_ms=fmt.frame_duration_ms,
    )


def _frame(
    chunk: common_pb2.AudioChunk, *, end_of_stream: bool = False
) -> VoiceConversionAudioFrame:
    fmt = chunk.format
    return VoiceConversionAudioFrame(
        pcm=chunk.pcm,
        sequence=chunk.sequence,
        media_timestamp_samples=chunk.media_timestamp_samples,
        sample_rate_hz=fmt.sample_rate_hz,
        channels=fmt.channels,
        frame_duration_ms=fmt.frame_duration_ms,
        encoding=common_pb2.AudioFormat.Encoding.Name(fmt.encoding),
        end_of_stream=end_of_stream or chunk.end_of_stream,
    )


async def main() -> None:
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("XAVATAR_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    servicer = VoiceConversionServicer()

    def register(server: grpc.aio.Server) -> None:
        voice_conversion_pb2_grpc.add_VoiceConversionServiceServicer_to_server(servicer, server)

    await serve_grpc(
        bind=os.environ.get("XAVATAR_BIND", config.scheduler.bindings.voice_conversion),
        service_name="xavatar.v1.VoiceConversionService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())
