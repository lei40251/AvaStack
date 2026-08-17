from __future__ import annotations

import asyncio
import os
from pathlib import Path

import grpc
from google.protobuf import empty_pb2
from xavatar.v1 import common_pb2, tts_pb2_grpc
from xavatar_common.config import load_config
from xavatar_common.grpc_runtime import serve_grpc

from .core import AudioFormat, SynthesisRequest, ToneTTS, TtsScenario


class TtsServicer(tts_pb2_grpc.TtsServiceServicer):
    def __init__(self, model: ToneTTS | None = None) -> None:
        self.model = model or ToneTTS()

    async def Synthesize(self, request, context):  # noqa: N802
        fmt = request.target_audio_format
        core_request = SynthesisRequest(
            synthesis_id=request.synthesis_id,
            voice_id=request.voice_id,
            text=request.text,
            speaking_rate=request.speaking_rate or 1.0,
            target_audio_format=AudioFormat(
                encoding=common_pb2.AudioFormat.Encoding.Name(fmt.encoding),
                sample_rate_hz=fmt.sample_rate_hz,
                channels=fmt.channels,
                frame_duration_ms=fmt.frame_duration_ms,
            ),
            segment_index=request.segment_index,
            generation=request.context.generation or 1,
        )
        async for chunk in self.model.synthesize(core_request):
            yield common_pb2.AudioChunk(
                context=request.context,
                stream_id=chunk.synthesis_id,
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

    async def Cancel(self, request, context):  # noqa: N802
        await self.model.cancel(request.synthesis_id)
        return empty_pb2.Empty()


async def main() -> None:
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("XAVATAR_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    # The running M1 profile emits one second of deterministic audio so
    # interruption and queue flushing are observable end to end.
    servicer = TtsServicer(ToneTTS(TtsScenario(chunk_count=50, chunk_interval_ms=20)))

    def register(server: grpc.aio.Server) -> None:
        tts_pb2_grpc.add_TtsServiceServicer_to_server(servicer, server)

    await serve_grpc(
        bind=os.environ.get("XAVATAR_BIND", config.scheduler.bindings.tts),
        service_name="xavatar.v1.TtsService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())
