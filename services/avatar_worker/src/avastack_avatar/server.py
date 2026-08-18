from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

import grpc
from avastack.v1 import (
    avatar_pb2,
    avatar_pb2_grpc,
    common_pb2,
    orchestrator_pb2_grpc,
    scheduler_pb2,
    scheduler_pb2_grpc,
    voice_conversion_pb2,
    voice_conversion_pb2_grpc,
)
from avastack_common.config import AppConfig, load_config
from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.grpc_runtime import abort_avastack, metadata_value, serve_grpc
from avastack_common.pipeline import ConversationMode, InputMode, SpeechOutputMode
from avastack_common.proto import pipeline_from_proto
from google.protobuf import empty_pb2

from .core import ActionStatus, AvatarAction, AvatarState
from .media import AiortcMediaAdapter, LiveKitMediaAdapter


# ---------------------------------------------------------------------------
# Avatar Worker 的 gRPC 服务与音频路由。
# ---------------------------------------------------------------------------
# 本模块承担两层职责：
#   * AudioRouter：把 16 kHz 麦克风 PCM 按会话 PipelineSpec 路由到三条路径
#     ——PASSTHROUGH 直连回环、VOICE_CONVERSION 连续流式转换、TTS 会话的
#     ASR 上行（IngestAudio 到 Orchestrator）；路由绝不跨会话串流；
#   * AvatarServicer：实现 AvatarWorkerService 的四个 RPC（创建会话 / SDP
#     协商 / 双向流式驱动 / 关闭会话），并把动作、打断等事件回报给调用方。
# 会话关闭时按序归还 Scheduler 租约、关闭 gRPC 通道与媒体后端资源。
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class _VoiceStream:
    """一路活跃的 Voice Conversion 上行流的内部状态。

    ``queue`` 承载待发送的 16 kHz PCM（None 表示结束哨兵）；
    ``task`` 为后台发送任务（持续把队列内容写入 gRPC 双向流）；
    ``lease_id`` 为向 Scheduler 租用的资源租约 ID（关闭时归还）；
    ``channel`` 为指向 VC 服务的 gRPC 通道。
    """
    queue: asyncio.Queue[bytes | None]
    task: asyncio.Task[None]
    lease_id: str
    channel: grpc.aio.Channel


@dataclass(slots=True)
class _AsrInputStream:
    """一路活跃的 ASR（音频上行）流的内部状态。

    ``queue`` 承载待上送 Orchestrator 的 AudioChunk（None 表示结束）；
    ``task`` 为后台 IngestAudio 发送任务；``channel`` 指向 Orchestrator；
    ``context`` 为随帧携带的请求上下文；``sequence`` 为已发送帧序号。
    """
    queue: asyncio.Queue[common_pb2.AudioChunk | None]
    task: asyncio.Task[None]
    channel: grpc.aio.Channel
    context: common_pb2.RequestContext
    sequence: int = 0


class AudioRouter:
    """Routes normalized 16 kHz browser PCM without crossing Session boundaries."""

    def __init__(self, state: AvatarState, media, config: AppConfig) -> None:
        # state：Avatar 会话状态机；media：媒体后端（aiortc 或 LiveKit）。
        self.state = state
        self.media = media
        # 到 Scheduler 的常驻 gRPC 通道（用于租用 / 归还 VC 资源）。
        self.scheduler_channel = grpc.aio.insecure_channel(config.services.scheduler)
        self.scheduler = scheduler_pb2_grpc.ResourceSchedulerServiceStub(self.scheduler_channel)
        # 直连（PASSTHROUGH）模式下的自增序列号表：session_id -> 下一帧序号。
        self._direct_sequences: dict[str, int] = {}
        # 活跃 VC 上行流表：session_id -> _VoiceStream。
        self._voice_streams: dict[str, _VoiceStream] = {}
        # 活跃 ASR 上行流表：session_id -> _AsrInputStream。
        self._asr_streams: dict[str, _AsrInputStream] = {}
        # Orchestrator 端点与默认语言绑定表：bind_session 时写入。
        self._orchestrator_endpoints: dict[str, str] = {}
        self._languages: dict[str, str] = {}
        # 全局互斥锁：保护各流表的惰性创建（防重复建流）。
        self._lock = asyncio.Lock()

    async def bind_session(
        self, session_id: str, *, orchestrator_endpoint: str, language: str
    ) -> None:
        """记录会话的 Orchestrator 端点与语言（ASR / VC 建流时使用）。"""
        self._orchestrator_endpoints[session_id] = orchestrator_endpoint
        self._languages[session_id] = language or "zh-CN"

    async def handle_pcm(self, session_id: str, pcm: bytes) -> None:
        """处理一帧 16 kHz 浏览器麦克风 PCM（媒体层回调入口）。

        按会话 PipelineSpec 的 speech_output_mode 分三条路径：
          * PASSTHROUGH：直连回环——原样驱动会话并推送到输出轨道；
          * VOICE_CONVERSION：送入 VC 上行流做连续流式转换（带背压）；
          * TTS（仅 LIVE_AUDIO + LLM_CHAT 组合）：作为 ASR 输入上送
            Orchestrator（IngestAudio），序列 / 时间戳按 16 kHz 20 ms 推进。
        其它组合不消费麦克风输入。
        """
        session = await self.state.get(session_id)
        # 路径 1：直通（PASSTHROUGH）——不经任何模型，原样回环到输出。
        if session.pipeline.speech_output_mode is SpeechOutputMode.PASSTHROUGH:
            # 直通帧序列在路由内自增（不依赖状态机序列）。
            sequence = self._direct_sequences.get(session_id, 0) + 1
            self._direct_sequences[session_id] = sequence
            # 直通帧同样走状态机（单音频源校验 + 代际 / 序列推进），来源为 PASSTHROUGH。
            await self.state.drive_audio(
                session_id,
                source="PASSTHROUGH",
                generation=session.generation,
                sequence=sequence,
                pcm=pcm,
            )
            # 直通帧原样推送到输出轨道（16 kHz）。
            await self.media.push_audio(session_id, pcm, sample_rate_hz=16_000)
            return
        # 路径 2：Voice Conversion 连续流式转换。
        if session.pipeline.speech_output_mode is SpeechOutputMode.VOICE_CONVERSION:
            # 惰性创建 / 复用该会话的 VC 上行流。
            stream = await self._voice_stream(session_id)
            # 后台任务已退出：说明转换流已停，向上抛 UNAVAILABLE。
            if stream.task.done():
                await stream.task
                raise AvaStackError(ErrorCode.UNAVAILABLE, "Voice Conversion stream stopped")
            # 有界队列背压：满时丢最旧帧，保持实时性。
            if stream.queue.full():
                stream.queue.get_nowait()
            await stream.queue.put(pcm)
            return
        # 路径 3：LLM 会话的 ASR 上行（仅 LIVE_AUDIO + LLM_CHAT + TTS 组合）。
        if (
            session.pipeline.input_mode is InputMode.LIVE_AUDIO
            and session.pipeline.conversation_mode is ConversationMode.LLM_CHAT
            and session.pipeline.speech_output_mode is SpeechOutputMode.TTS
        ):
            stream = await self._asr_stream(session_id)
            if stream.task.done():
                await stream.task
                raise AvaStackError(ErrorCode.UNAVAILABLE, "Orchestrator audio stream stopped")
            # 帧序号自增，时间戳按 320 采样（20 ms @ 16 kHz）推进。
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
            # ASR 队列满：直接抛 UNAVAILABLE（背压即失败，不丢帧）。
            if stream.queue.full():
                raise AvaStackError(ErrorCode.UNAVAILABLE, "ASR input backpressure limit reached")
            await stream.queue.put(chunk)

    async def _asr_stream(self, session_id: str) -> _AsrInputStream:
        """惰性创建（或复用）该会话的 ASR 上行流。

        首次调用时向 Orchestrator 发起 IngestAudio 双向流，并启动后台发送
        任务把队列中的帧持续写入；请求上下文携带会话信息与代际。
        """
        async with self._lock:
            existing = self._asr_streams.get(session_id)
            if existing is not None:
                return existing
            # 会话必须先完成 bind_session，否则缺少 Orchestrator 端点。
            endpoint = self._orchestrator_endpoints.get(session_id)
            if not endpoint:
                raise AvaStackError(ErrorCode.FAILED_PRECONDITION, "Orchestrator binding missing")
            session = await self.state.get(session_id)
            request_context = common_pb2.RequestContext(
                request_id=f"media-{session_id}",
                trace_id=f"media-{session_id}",
                tenant_id="tenant-dev",
                session_id=session_id,
                generation=session.generation,
            )
            # 有界队列（50 帧）：None 为结束哨兵。
            queue: asyncio.Queue[common_pb2.AudioChunk | None] = asyncio.Queue(maxsize=50)
            channel = grpc.aio.insecure_channel(endpoint)
            stub = orchestrator_pb2_grpc.OrchestratorServiceStub(channel)

            # 队列 -> 请求迭代器：把队首元素逐个 yield 给 gRPC 流，None 结束。
            async def requests():
                while True:
                    chunk = await queue.get()
                    if chunk is None:
                        return
                    yield chunk

            async def run() -> None:
                await stub.IngestAudio(requests())

            # 后台任务：持续把队列内容发送到 Orchestrator 的 IngestAudio。
            task = asyncio.create_task(run(), name=f"asr-input-{session_id}")
            stream = _AsrInputStream(queue, task, channel, request_context)
            self._asr_streams[session_id] = stream
            return stream

    async def _voice_stream(self, session_id: str) -> _VoiceStream:
        """惰性创建（或复用）该会话的 VC 上行流。

        首次调用时向 Scheduler 租用 VOICE_CONVERSION 资源并解析其端点，然后
        启动后台任务 _run_voice_conversion（gRPC 双向流 + 队列驱动），
        租约在流关闭时归还。
        """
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
            # 向 Scheduler 租用流级 VC 资源，scope 限定到本会话。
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
            # 从租用结果中取 VC 服务端点。
            endpoint = next(
                item.endpoint.endpoint
                for item in binding.resources
                if item.kind == scheduler_pb2.RESOURCE_KIND_VOICE_CONVERSION
            )
            channel = grpc.aio.insecure_channel(endpoint)
            queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=50)
            # 启动后台双向流任务（发送队列中的帧并消费转换结果）。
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
        """后台任务：驱动一条 VC 双向流并消费转换结果。

        流程：先发送 start 消息（声明 16k -> 24k 格式与配置），随后把队列中的
        16 kHz PCM 逐帧作为 audio 消息发送，队列收到 None 时发送
        END_OF_STREAM 控制消息结束上行；下行持续接收转换后的 24 kHz 块，
        逐块驱动会话（单音频源校验）并推送到输出轨道。该任务随流关闭
        或通道断开而结束。
        """
        stub = voice_conversion_pb2_grpc.VoiceConversionServiceStub(channel)

        # 请求生成器：start -> audio 帧序列 -> END_OF_STREAM。
        async def requests():
            # 首条消息：start，声明输入 16k / 输出 24k 的 PCM_S16LE 20 ms 格式。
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
            # 音频帧序号（从 1 开始），时间戳按 320 采样（20 ms @ 16 kHz）推进。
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
            # 队列耗尽（None 哨兵）：发送 END_OF_STREAM 结束上行。
            yield voice_conversion_pb2.VoiceConversionRequest(
                control=voice_conversion_pb2.VoiceConversionControl(
                    type=voice_conversion_pb2.VoiceConversionControl.END_OF_STREAM
                )
            )

        # 消费下行：逐块驱动会话（来源固定为 VOICE_CONVERSION）。
        async for chunk in stub.Convert(requests()):
            marker = await self.state.drive_audio(
                session_id,
                source="VOICE_CONVERSION",
                generation=context.generation,
                sequence=chunk.sequence,
                pcm=chunk.pcm,
            )
            # 帧被受理（marker 非空）才推送到输出轨道（旧代际帧被忽略）。
            if marker is not None:
                await self.media.push_audio(session_id, chunk.pcm, sample_rate_hz=24_000)

    async def close(self, session_id: str) -> None:
        """关闭会话的全部媒体上行流（幂等）。

        依次：清空直连序列 / 端点 / 语言绑定，发送 ASR 流结束哨兵并等待任务
        退出、关闭其通道；发送 VC 流结束哨兵、等待任务退出、归还 Scheduler
        租约并关闭通道。
        """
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
        """关闭所有已建流的会话并关闭 Scheduler 通道（服务退出时调用）。"""
        for session_id in tuple(set(self._voice_streams) | set(self._asr_streams)):
            await self.close(session_id)
        await self.scheduler_channel.close()


class AvatarServicer(avatar_pb2_grpc.AvatarWorkerServiceServicer):
    """Avatar Worker 的 gRPC 服务实现。

    提供四个 RPC：
      * CreateAvatarSession：创建会话、绑定媒体后端与音频路由；
      * NegotiateWebRtc：aiortc 直连模式的 SDP 协商；
      * Drive：双向流式驱动——接收音频、动作指令与控制消息，回报
        受理 / 完成 / 打断事件；
      * CloseAvatarSession：释放会话相关资源。
    """
    def __init__(self, state: AvatarState, media, audio_router: AudioRouter | None = None) -> None:
        """构造服务：注入状态机、媒体后端与音频路由（可缺省）。"""
        self.state = state
        self.media = media
        self.audio_router = audio_router

    async def CreateAvatarSession(self, request, context):  # noqa: N802
        """创建 Avatar 会话并返回媒体描述（传输方式 / offer URL / LiveKit 绑定）。"""
        try:
            # 从协议消息还原 PipelineSpec（会话创建幂等，管线须一致）。
            pipeline = pipeline_from_proto(request.pipeline_spec)
            await self.state.create(request.session_id, pipeline)
            # LiveKit 后端需要主动加入房间；aiortc 后端无此步骤。
            if hasattr(self.media, "create_session"):
                await self.media.create_session(request.session_id, request.livekit_join)
            # 绑定 Orchestrator 端点与语言，供后续 ASR / VC 建流使用。
            if self.audio_router is not None:
                await self.audio_router.bind_session(
                    request.session_id,
                    orchestrator_endpoint=request.orchestrator_endpoint.endpoint,
                    language=request.language,
                )
            # 返回引擎能力清单与媒体描述（recording 恒为 False：当前里程碑不启用录制）。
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
        # 协议 / 管线非法：按 INVALID_ARGUMENT 中止；业务错误走 abort_avastack 映射。
        except (KeyError, ValueError) as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def NegotiateWebRtc(self, request, context):  # noqa: N802
        """SDP 协商（仅 aiortc 直连模式；LiveKit 模式由 SDK 接管 ICE）。

        校验请求中的两个会话 ID 一致后转交媒体适配器完成 offer / answer，
        返回本端 answer 的 type 与 sdp。
        """
        try:
            if request.avatar_session_id != request.session_id:
                raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "Avatar Session binding mismatch")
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
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def Drive(self, request_iterator, context):  # noqa: N802
        """双向流式驱动：消费驱动请求，回报 Avatar 事件。

        会话 ID 取自请求元数据 x-session-id，可被每个消息自带的
        context.session_id 覆盖。按 payload 类型分派：
          * audio：驱动音频帧（来源由元数据 x-audio-source 决定，默认 TTS），
            受理后推送媒体并回报 AUDIO_ACCEPTED；
          * action：提交动作并按仲裁结果回报 REJECTED / ACCEPTED，受理后
            模拟执行（duration_ms）再回报 COMPLETED；
          * control：处理 INTERRUPT（推进代际 + 清空媒体缓冲）。
        """
        # 流级会话 ID：优先来自元数据，可被消息内上下文覆盖。
        session_id = metadata_value(context, "x-session-id")
        async for request in request_iterator:
            payload = request.WhichOneof("payload")
            try:
                # ---- audio：驱动音频帧（TTS 输出或直通帧）。
                if payload == "audio":
                    audio = request.audio
                    session_id = audio.context.session_id or session_id
                    # 驱动会话（来源 / 代际 / 序列校验），marker 为空表示旧代际帧被忽略。
                    marker = await self.state.drive_audio(
                        session_id,
                        source=metadata_value(context, "x-audio-source") or "TTS",
                        generation=audio.context.generation,
                        sequence=audio.sequence,
                        pcm=audio.pcm,
                    )
                    # 旧代际帧：不推送媒体、不回报事件。
                    if marker is None:
                        continue
                    # 推送到媒体后端（aiortc / LiveKit 均支持）。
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
                # ---- action：动作指令（仲裁由状态机完成）。
                elif payload == "action":
                    action = request.action
                    session_id = action.context.session_id or session_id
                    # 提交动作：内部做通道 / 名称校验与优先级仲裁。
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
                    # 被拒绝：回报 rejected 事件。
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
                    # 已完成的重复提交：回报 completed 事件。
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
                    # 受理：先回报 accepted，再模拟执行动作。
                    yield avatar_pb2.AvatarDriveEvent(
                        context=action.context,
                        action_id=action.action_id,
                        action_accepted=common_pb2.AvatarActionAccepted(
                            action_id=action.action_id,
                            state=common_pb2.AVATAR_ACTION_STATE_ACCEPTED,
                        ),
                    )
                    # 模拟动作执行：等待 duration_ms（上限 50 ms，保证流式响应及时）。
                    await asyncio.sleep(min(action.duration_ms / 1000, 0.05))
                    # 模拟完成：标记 COMPLETED 并回报 completed 事件。
                    await self.state.complete_action(session_id, action.action_id)
                    yield avatar_pb2.AvatarDriveEvent(
                        context=action.context,
                        action_id=action.action_id,
                        action_completed=common_pb2.AvatarActionCompleted(
                            action_id=action.action_id,
                            state=common_pb2.AVATAR_ACTION_STATE_COMPLETED,
                        ),
                    )
                # ---- control：控制消息（当前支持 INTERRUPT）。
                elif payload == "control":
                    # 控制消息要求流已绑定会话 ID。
                    if not session_id:
                        raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "Drive stream is not bound")
                    # 打断：推进代际（旧音频失效）+ 清空媒体缓冲，回报 INTERRUPTED。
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
                # 未知 / 空载荷：协议错误。
                else:
                    raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "Drive payload is required")
            # 动作失败仍回报 rejected 事件（保持流式协议），其余错误中止流。
            except AvaStackError as error:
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
                    await abort_avastack(context, error)

    async def CloseAvatarSession(self, request, context):  # noqa: N802
        """关闭会话：释放音频路由（归还租约）、媒体与状态机资源。"""
        if self.audio_router is not None:
            await self.audio_router.close(request.session_id)
        await self.media.close(request.session_id)
        await self.state.close(request.session_id)
        return empty_pb2.Empty()


async def main() -> None:
    """进程入口：装配配置、状态机、媒体后端与音频路由，随后启动 gRPC 服务。"""
    root = Path(__file__).parents[4]
    # 配置默认取仓库 dev-wsl-mock profile，可用 AVASTACK_CONFIG 环境变量覆盖。
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    state = AvatarState()
    # 按配置选择媒体后端：aiortc（默认直连）或 LiveKit（互斥 profile）。
    media = (
        AiortcMediaAdapter() if config.runtime.media_backend == "aiortc" else LiveKitMediaAdapter()
    )
    audio_router = AudioRouter(state, media, config)
    # 把麦克风 PCM 上行入口接到 AudioRouter（两个后端均通过 input_handler 回调）。
    if isinstance(media, (AiortcMediaAdapter, LiveKitMediaAdapter)):
        media.set_input_handler(audio_router.handle_pcm)
    servicer = AvatarServicer(state, media, audio_router)
    bind = os.environ.get("AVASTACK_BIND", config.scheduler.bindings.avatar)

    def register(server: grpc.aio.Server) -> None:
        avatar_pb2_grpc.add_AvatarWorkerServiceServicer_to_server(servicer, server)

    # 服务退出（finally）时先关音频路由（归还租约），再关媒体后端（释放连接）。
    try:
        await serve_grpc(
            bind=bind,
            service_name="avastack.v1.AvatarWorkerService",
            register=register,
        )
    finally:
        await audio_router.close_all()
        await media.close_all()


if __name__ == "__main__":
    asyncio.run(main())
