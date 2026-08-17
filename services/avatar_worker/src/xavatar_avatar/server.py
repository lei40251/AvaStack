from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

import grpc
from google.protobuf import empty_pb2
from xavatar.v1 import (
    avatar_pb2,
    avatar_pb2_grpc,
    common_pb2,
    orchestrator_pb2_grpc,
    scheduler_pb2,
    scheduler_pb2_grpc,
    voice_conversion_pb2,
    voice_conversion_pb2_grpc,
)
from xavatar_common.config import AppConfig, load_config
from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.grpc_runtime import abort_xavatar, metadata_value, serve_grpc
from xavatar_common.pipeline import ConversationMode, InputMode, SpeechOutputMode
from xavatar_common.proto import pipeline_from_proto

from .core import ActionStatus, AvatarAction, AvatarState
from .media import AiortcMediaAdapter, LiveKitMediaAdapter


@dataclass(slots=True)
class _VoiceStream:
    queue: asyncio.Queue[bytes | None]
    task: asyncio.Task[None]
    lease_id: str
    channel: grpc.aio.Channel


@dataclass(slots=True)
class _AsrInputStream:
    queue: asyncio.Queue[common_pb2.AudioChunk | None]
    task: asyncio.Task[None]
    channel: grpc.aio.Channel
    context: common_pb2.RequestContext
    sequence: int = 0


class AudioRouter:
    """Routes normalized 16 kHz browser PCM without crossing Session boundaries."""

    def __init__(self, state: AvatarState, media, config: AppConfig) -> None:
        self.state = state
        self.media = media
        self.scheduler_channel = grpc.aio.insecure_channel(config.services.scheduler)
        self.scheduler = scheduler_pb2_grpc.ResourceSchedulerServiceStub(self.scheduler_channel)
        self._direct_sequences: dict[str, int] = {}
        self._voice_streams: dict[str, _VoiceStream] = {}
        self._asr_streams: dict[str, _AsrInputStream] = {}
        self._orchestrator_endpoints: dict[str, str] = {}
        self._languages: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def bind_session(
        self, session_id: str, *, orchestrator_endpoint: str, language: str
    ) -> None:
        self._orchestrator_endpoints[session_id] = orchestrator_endpoint
        self._languages[session_id] = language or "zh-CN"

    async def handle_pcm(self, session_id: str, pcm: bytes) -> None:
        session = await self.state.get(session_id)
        if session.pipeline.speech_output_mode is SpeechOutputMode.PASSTHROUGH:
            sequence = self._direct_sequences.get(session_id, 0) + 1
            self._direct_sequences[session_id] = sequence
            await self.state.drive_audio(
                session_id,
                source="PASSTHROUGH",
                generation=session.generation,
                sequence=sequence,
                pcm=pcm,
            )
            await self.media.push_audio(session_id, pcm, sample_rate_hz=16_000)
            return
        if session.pipeline.speech_output_mode is SpeechOutputMode.VOICE_CONVERSION:
            stream = await self._voice_stream(session_id)
            if stream.task.done():
                await stream.task
                raise XAvatarError(ErrorCode.UNAVAILABLE, "Voice Conversion stream stopped")
            if stream.queue.full():
                stream.queue.get_nowait()
            await stream.queue.put(pcm)
            return
        if (
            session.pipeline.input_mode is InputMode.LIVE_AUDIO
            and session.pipeline.conversation_mode is ConversationMode.LLM_CHAT
            and session.pipeline.speech_output_mode is SpeechOutputMode.TTS
        ):
            stream = await self._asr_stream(session_id)
            if stream.task.done():
                await stream.task
                raise XAvatarError(ErrorCode.UNAVAILABLE, "Orchestrator audio stream stopped")
            stream.sequence += 1
            chunk = common_pb2.AudioChunk(
                context=stream.context,
                stream_id=f"asr-{session_id}",
                sequence=stream.sequence,
                media_timestamp_samples=(stream.sequence - 1) * 320,
                format=common_pb2.AudioFormat(
                    encoding=common_pb2.AudioFormat.PCM_S16LE,
                    sample_rate_hz=16_000,
                    channels=1,
                    frame_duration_ms=20,
                ),
                pcm=pcm,
            )
            if stream.queue.full():
                raise XAvatarError(ErrorCode.UNAVAILABLE, "ASR input backpressure limit reached")
            await stream.queue.put(chunk)

    async def _asr_stream(self, session_id: str) -> _AsrInputStream:
        async with self._lock:
            existing = self._asr_streams.get(session_id)
            if existing is not None:
                return existing
            endpoint = self._orchestrator_endpoints.get(session_id)
            if not endpoint:
                raise XAvatarError(ErrorCode.FAILED_PRECONDITION, "Orchestrator binding missing")
            session = await self.state.get(session_id)
            request_context = common_pb2.RequestContext(
                request_id=f"media-{session_id}",
                trace_id=f"media-{session_id}",
                tenant_id="tenant-dev",
                session_id=session_id,
                generation=session.generation,
            )
            queue: asyncio.Queue[common_pb2.AudioChunk | None] = asyncio.Queue(maxsize=50)
            channel = grpc.aio.insecure_channel(endpoint)
            stub = orchestrator_pb2_grpc.OrchestratorServiceStub(channel)

            async def requests():
                while True:
                    chunk = await queue.get()
                    if chunk is None:
                        return
                    yield chunk

            async def run() -> None:
                await stub.IngestAudio(requests())

            task = asyncio.create_task(run(), name=f"asr-input-{session_id}")
            stream = _AsrInputStream(queue, task, channel, request_context)
            self._asr_streams[session_id] = stream
            return stream

    async def _voice_stream(self, session_id: str) -> _VoiceStream:
        async with self._lock:
            existing = self._voice_streams.get(session_id)
            if existing is not None:
                return existing
            session = await self.state.get(session_id)
            context = common_pb2.RequestContext(
                request_id=f"audio-{session_id}",
                trace_id=f"audio-{session_id}",
                tenant_id="tenant-dev",
                session_id=session_id,
                generation=session.generation,
            )
            binding = await self.scheduler.AcquireResources(
                scheduler_pb2.AcquireResourcesRequest(
                    context=context,
                    scope=common_pb2.LEASE_SCOPE_STREAM,
                    scope_id=f"{session_id}:voice-conversion",
                    tenant_id="tenant-dev",
                    requirements=[
                        scheduler_pb2.ResourceRequirement(
                            kind=scheduler_pb2.RESOURCE_KIND_VOICE_CONVERSION
                        )
                    ],
                ),
                metadata=(("x-service-instance-id", "static-avatar"),),
            )
            endpoint = next(
                item.endpoint.endpoint
                for item in binding.resources
                if item.kind == scheduler_pb2.RESOURCE_KIND_VOICE_CONVERSION
            )
            channel = grpc.aio.insecure_channel(endpoint)
            queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=50)
            task = asyncio.create_task(
                self._run_voice_conversion(
                    session_id,
                    context,
                    session.pipeline.voice_conversion_profile_id or "test",
                    queue,
                    channel,
                ),
                name=f"voice-conversion-{session_id}",
            )
            stream = _VoiceStream(queue, task, binding.lease_id, channel)
            self._voice_streams[session_id] = stream
            return stream

    async def _run_voice_conversion(
        self,
        session_id: str,
        context: common_pb2.RequestContext,
        profile_id: str,
        queue: asyncio.Queue[bytes | None],
        channel: grpc.aio.Channel,
    ) -> None:
        stub = voice_conversion_pb2_grpc.VoiceConversionServiceStub(channel)

        async def requests():
            yield voice_conversion_pb2.VoiceConversionRequest(
                start=voice_conversion_pb2.VoiceConversionStart(
                    context=context,
                    voice_stream_id=f"vc-{session_id}",
                    voice_conversion_profile_id=profile_id,
                    input_format=common_pb2.AudioFormat(
                        encoding=common_pb2.AudioFormat.PCM_S16LE,
                        sample_rate_hz=16_000,
                        channels=1,
                        frame_duration_ms=20,
                    ),
                    output_format=common_pb2.AudioFormat(
                        encoding=common_pb2.AudioFormat.PCM_S16LE,
                        sample_rate_hz=24_000,
                        channels=1,
                        frame_duration_ms=20,
                    ),
                )
            )
            sequence = 0
            while True:
                pcm = await queue.get()
                if pcm is None:
                    break
                sequence += 1
                yield voice_conversion_pb2.VoiceConversionRequest(
                    audio=common_pb2.AudioChunk(
                        context=context,
                        stream_id=f"vc-{session_id}",
                        sequence=sequence,
                        media_timestamp_samples=(sequence - 1) * 320,
                        format=common_pb2.AudioFormat(
                            encoding=common_pb2.AudioFormat.PCM_S16LE,
                            sample_rate_hz=16_000,
                            channels=1,
                            frame_duration_ms=20,
                        ),
                        pcm=pcm,
                    )
                )
            yield voice_conversion_pb2.VoiceConversionRequest(
                control=voice_conversion_pb2.VoiceConversionControl(
                    type=voice_conversion_pb2.VoiceConversionControl.END_OF_STREAM
                )
            )

        async for chunk in stub.Convert(requests()):
            marker = await self.state.drive_audio(
                session_id,
                source="VOICE_CONVERSION",
                generation=context.generation,
                sequence=chunk.sequence,
                pcm=chunk.pcm,
            )
            if marker is not None:
                await self.media.push_audio(session_id, chunk.pcm, sample_rate_hz=24_000)

    async def close(self, session_id: str) -> None:
        self._direct_sequences.pop(session_id, None)
        self._orchestrator_endpoints.pop(session_id, None)
        self._languages.pop(session_id, None)
        asr_stream = self._asr_streams.pop(session_id, None)
        if asr_stream is not None:
            await asr_stream.queue.put(None)
            await asyncio.gather(asr_stream.task, return_exceptions=True)
            await asr_stream.channel.close()
        stream = self._voice_streams.pop(session_id, None)
        if stream is not None:
            await stream.queue.put(None)
            await asyncio.gather(stream.task, return_exceptions=True)
            await self.scheduler.ReleaseLease(
                scheduler_pb2.ReleaseLeaseRequest(lease_id=stream.lease_id)
            )
            await stream.channel.close()

    async def close_all(self) -> None:
        for session_id in tuple(set(self._voice_streams) | set(self._asr_streams)):
            await self.close(session_id)
        await self.scheduler_channel.close()


class AvatarServicer(avatar_pb2_grpc.AvatarWorkerServiceServicer):
    def __init__(self, state: AvatarState, media, audio_router: AudioRouter | None = None) -> None:
        self.state = state
        self.media = media
        self.audio_router = audio_router

    async def CreateAvatarSession(self, request, context):  # noqa: N802
        try:
            pipeline = pipeline_from_proto(request.pipeline_spec)
            await self.state.create(request.session_id, pipeline)
            if hasattr(self.media, "create_session"):
                await self.media.create_session(request.session_id, request.livekit_join)
            if self.audio_router is not None:
                await self.audio_router.bind_session(
                    request.session_id,
                    orchestrator_endpoint=request.orchestrator_endpoint.endpoint,
                    language=request.language,
                )
            capabilities = sorted(self.state.engine.capabilities)
            return avatar_pb2.CreateAvatarSessionResponse(
                context=request.context,
                avatar_session_id=request.session_id,
                status=common_pb2.SESSION_STATUS_CONNECTING,
                capabilities=avatar_pb2.AvatarCapabilities(capabilities=capabilities),
                media=common_pb2.MediaDescriptor(
                    transport=(
                        "livekit-room"
                        if request.livekit_join.room_name
                        else "aiortc-direct"
                    ),
                    offer_url=(
                        ""
                        if request.livekit_join.room_name
                        else f"/api/v1/sessions/{request.session_id}/webrtc/offer"
                    ),
                    ws_url=request.livekit_join.ws_url,
                    room_name=request.livekit_join.room_name,
                    recording_enabled=False,
                ),
            )
        except (KeyError, ValueError) as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        except XAvatarError as error:
            await abort_xavatar(context, error)

    async def NegotiateWebRtc(self, request, context):  # noqa: N802
        try:
            if request.avatar_session_id != request.session_id:
                raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "Avatar Session binding mismatch")
            answer_type, answer_sdp = await self.media.negotiate(
                request.session_id,
                sdp_type=request.type,
                sdp=request.sdp,
            )
            return avatar_pb2.NegotiateWebRtcResponse(
                context=request.context,
                type=answer_type,
                sdp=answer_sdp,
            )
        except XAvatarError as error:
            await abort_xavatar(context, error)

    async def Drive(self, request_iterator, context):  # noqa: N802
        session_id = metadata_value(context, "x-session-id")
        async for request in request_iterator:
            payload = request.WhichOneof("payload")
            try:
                if payload == "audio":
                    audio = request.audio
                    session_id = audio.context.session_id or session_id
                    marker = await self.state.drive_audio(
                        session_id,
                        source=metadata_value(context, "x-audio-source") or "TTS",
                        generation=audio.context.generation,
                        sequence=audio.sequence,
                        pcm=audio.pcm,
                    )
                    if marker is None:
                        continue
                    if hasattr(self.media, "push_audio"):
                        await self.media.push_audio(
                            session_id,
                            audio.pcm,
                            sample_rate_hz=audio.format.sample_rate_hz,
                        )
                    yield avatar_pb2.AvatarDriveEvent(
                        context=audio.context,
                        state=avatar_pb2.AvatarWorkerState(
                            state="AUDIO_ACCEPTED",
                            current_generation=audio.context.generation,
                            detail=marker,
                        ),
                    )
                elif payload == "action":
                    action = request.action
                    session_id = action.context.session_id or session_id
                    status = await self.state.submit_action(
                        session_id,
                        AvatarAction(
                            action.action_id,
                            common_pb2.AvatarActionChannel.Name(action.channel)
                            .removeprefix("AVATAR_ACTION_CHANNEL_")
                            .lower(),
                            action.name,
                            common_pb2.AvatarActionSource.Name(action.source)
                            .removeprefix("AVATAR_ACTION_SOURCE_")
                            .upper(),
                            action.priority,
                            action.start_at_media_timestamp_samples,
                            action.duration_ms,
                        ),
                    )
                    if status is ActionStatus.REJECTED:
                        yield avatar_pb2.AvatarDriveEvent(
                            context=action.context,
                            action_id=action.action_id,
                            action_rejected=common_pb2.AvatarActionRejected(
                                action_id=action.action_id,
                                state=common_pb2.AVATAR_ACTION_STATE_REJECTED,
                            ),
                        )
                        continue
                    if status is ActionStatus.COMPLETED:
                        yield avatar_pb2.AvatarDriveEvent(
                            context=action.context,
                            action_id=action.action_id,
                            action_completed=common_pb2.AvatarActionCompleted(
                                action_id=action.action_id,
                                state=common_pb2.AVATAR_ACTION_STATE_COMPLETED,
                            ),
                        )
                        continue
                    yield avatar_pb2.AvatarDriveEvent(
                        context=action.context,
                        action_id=action.action_id,
                        action_accepted=common_pb2.AvatarActionAccepted(
                            action_id=action.action_id,
                            state=common_pb2.AVATAR_ACTION_STATE_ACCEPTED,
                        ),
                    )
                    await asyncio.sleep(min(action.duration_ms / 1000, 0.05))
                    await self.state.complete_action(session_id, action.action_id)
                    yield avatar_pb2.AvatarDriveEvent(
                        context=action.context,
                        action_id=action.action_id,
                        action_completed=common_pb2.AvatarActionCompleted(
                            action_id=action.action_id,
                            state=common_pb2.AVATAR_ACTION_STATE_COMPLETED,
                        ),
                    )
                elif payload == "control":
                    if not session_id:
                        raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "Drive stream is not bound")
                    if request.control.type == common_pb2.AvatarControl.INTERRUPT:
                        await self.state.interrupt(session_id, request.control.generation)
                        if hasattr(self.media, "interrupt"):
                            await self.media.interrupt(session_id)
                        yield avatar_pb2.AvatarDriveEvent(
                            state=avatar_pb2.AvatarWorkerState(
                                state="INTERRUPTED",
                                current_generation=request.control.generation,
                            )
                        )
                else:
                    raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "Drive payload is required")
            except XAvatarError as error:
                if payload == "action":
                    yield avatar_pb2.AvatarDriveEvent(
                        context=request.action.context,
                        action_id=request.action.action_id,
                        action_rejected=common_pb2.AvatarActionRejected(
                            action_id=request.action.action_id,
                            state=common_pb2.AVATAR_ACTION_STATE_REJECTED,
                            error=common_pb2.BusinessError(
                                code=(
                                    common_pb2.UNSUPPORTED_ACTION
                                    if error.code is ErrorCode.UNSUPPORTED_ACTION
                                    else common_pb2.INVALID_REQUEST
                                ),
                                message=error.message,
                                request_id=request.action.context.request_id,
                            ),
                        ),
                    )
                else:
                    await abort_xavatar(context, error)

    async def CloseAvatarSession(self, request, context):  # noqa: N802
        if self.audio_router is not None:
            await self.audio_router.close(request.session_id)
        await self.media.close(request.session_id)
        await self.state.close(request.session_id)
        return empty_pb2.Empty()


async def main() -> None:
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("XAVATAR_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    state = AvatarState()
    media = (
        AiortcMediaAdapter() if config.runtime.media_backend == "aiortc" else LiveKitMediaAdapter()
    )
    audio_router = AudioRouter(state, media, config)
    if isinstance(media, (AiortcMediaAdapter, LiveKitMediaAdapter)):
        media.set_input_handler(audio_router.handle_pcm)
    servicer = AvatarServicer(state, media, audio_router)
    bind = os.environ.get("XAVATAR_BIND", config.scheduler.bindings.avatar)

    def register(server: grpc.aio.Server) -> None:
        avatar_pb2_grpc.add_AvatarWorkerServiceServicer_to_server(servicer, server)

    try:
        await serve_grpc(
            bind=bind,
            service_name="xavatar.v1.AvatarWorkerService",
            register=register,
        )
    finally:
        await audio_router.close_all()
        await media.close_all()


if __name__ == "__main__":
    asyncio.run(main())
