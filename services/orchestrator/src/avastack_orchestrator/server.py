"""编排器（Orchestrator）gRPC 服务端：会话回合编排、模型调用与打断。

本模块是编排器的传输与业务层：把控制面命令（文本/打断/动作）与媒体面音频摄入
翻译为回合推进、模型租约获取、LLM/TTS 调用与 Avatar 驱动，并对外发布会话事件流。
编排器拥有 Turn/generation 状态、模型租约、取消与事件日志（FR-003/FR-008/FR-022）。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import grpc
from avastack.v1 import (
    asr_pb2,
    asr_pb2_grpc,
    avatar_pb2,
    avatar_pb2_grpc,
    common_pb2,
    llm_pb2,
    llm_pb2_grpc,
    orchestrator_pb2,
    orchestrator_pb2_grpc,
    scheduler_pb2,
    scheduler_pb2_grpc,
    tts_pb2,
    tts_pb2_grpc,
)
from avastack_common.config import AppConfig, load_config
from avastack_common.errors import AvaStackError
from avastack_common.grpc_runtime import abort_avastack, serve_grpc
from avastack_common.pipeline import ConversationMode, InputMode, SpeechOutputMode
from avastack_common.proto import pipeline_from_proto, pipeline_to_proto
from google.protobuf import empty_pb2

from .state import OrchestratorState, SessionRuntime


class ModelClients:
    """模型客户端：持有到调度器、LLM、TTS 的通道，并按端点缓存 Avatar/ASR 通道。"""
    def __init__(self, config: AppConfig) -> None:
        self.scheduler_channel = grpc.aio.insecure_channel(config.services.scheduler)
        self.scheduler = scheduler_pb2_grpc.ResourceSchedulerServiceStub(self.scheduler_channel)
        self.llm_channel = grpc.aio.insecure_channel(config.scheduler.bindings.llm)
        self.llm = llm_pb2_grpc.LlmServiceStub(self.llm_channel)
        self.tts_channel = grpc.aio.insecure_channel(config.scheduler.bindings.tts)
        self.tts = tts_pb2_grpc.TtsServiceStub(self.tts_channel)
        self.endpoint_channels: dict[str, grpc.aio.Channel] = {}

    def avatar(self, endpoint: str) -> avatar_pb2_grpc.AvatarWorkerServiceStub:
        """按端点返回 Avatar Worker 的 stub（缓存通道）。"""
        return avatar_pb2_grpc.AvatarWorkerServiceStub(self._channel(endpoint))

    def asr(self, endpoint: str) -> asr_pb2_grpc.AsrServiceStub:
        """按端点返回 ASR 服务的 stub（缓存通道）。"""
        return asr_pb2_grpc.AsrServiceStub(self._channel(endpoint))

    def _channel(self, endpoint: str) -> grpc.aio.Channel:
        """按端点返回（并缓存）一个 gRPC 通道。"""
        channel = self.endpoint_channels.get(endpoint)
        if channel is None:
            channel = grpc.aio.insecure_channel(endpoint)
            self.endpoint_channels[endpoint] = channel
        return channel

    async def close(self) -> None:
        """关闭调度器、LLM、TTS 及所有按端点缓存的通道。"""
        await self.scheduler_channel.close()
        await self.llm_channel.close()
        await self.tts_channel.close()
        await asyncio.gather(
            *(channel.close() for channel in self.endpoint_channels.values()),
            return_exceptions=True,
        )


class OrchestratorServicer(orchestrator_pb2_grpc.OrchestratorServiceServicer):
    """编排器 servicer：实现会话启动/命令/音频摄入/事件订阅/停止。"""
    def __init__(self, state: OrchestratorState, clients: ModelClients | None = None) -> None:
        self.state = state
        self.clients = clients

    async def StartSession(self, request, context):  # noqa: N802
        """启动会话：解析 Avatar 绑定、登记运行态并发布会话开始事件。"""
        try:
            avatar_endpoint = next(
                (
                    item.endpoint.endpoint
                    for item in request.avatar_binding.resources
                    if item.kind == scheduler_pb2.RESOURCE_KIND_AVATAR
                ),
                None,
            )
            if not avatar_endpoint:
                raise ValueError("avatar binding is required")
            runtime = await self.state.start_session(
                SessionRuntime(
                    session_id=request.session_id,
                    tenant_id=request.context.tenant_id,
                    pipeline=pipeline_from_proto(request.pipeline_spec),
                    avatar_endpoint=avatar_endpoint,
                    avatar_session_id=request.avatar_session_id,
                    generation=request.expected_generation or 1,
                )
            )
            await self._publish(
                runtime,
                orchestrator_pb2.OrchestratorEvent(
                    context=request.context,
                    session_state=orchestrator_pb2.SessionStateEvent(
                        status=common_pb2.SESSION_STATUS_ACTIVE,
                        detail="session started",
                    ),
                ),
            )
            return orchestrator_pb2.StartSessionResponse(
                context=request.context,
                session_id=runtime.session_id,
                status=common_pb2.SESSION_STATUS_ACTIVE,
                generation=runtime.generation,
                pipeline_spec=pipeline_to_proto(runtime.pipeline),
            )
        except ValueError as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def SessionEvents(self, request_iterator, context):  # noqa: N802
        """命令流：处理文本输入/打断/动作/关闭命令并返回事件。"""
        async for command in request_iterator:
            kind = command.WhichOneof("command")
            try:
                runtime = await self.state.get(command.context.session_id)
                if kind == "text_input":
                    accepted = await self.state.accept_text(
                        runtime.session_id,
                        event_id=command.text_input.client_event_id,
                        text=command.text_input.text,
                    )
                    ready = _turn_event(
                        self._turn_context(command.context, int(accepted["generation"])),
                        str(accepted["turn_id"]),
                        common_pb2.TURN_STATUS_READY,
                        text=command.text_input.text,
                    )
                    if await self.state.claim_side_effect(
                        runtime.session_id, event_id=command.text_input.client_event_id
                    ):
                        ready = await self._publish(runtime, ready)
                        await self._start_turn(
                            runtime,
                            command.context,
                            accepted,
                            prompt=command.text_input.text,
                        )
                    yield ready
                elif kind == "interrupt":
                    for event in await self._interrupt(
                        runtime,
                        command.context,
                        event_id=command.interrupt.client_event_id,
                        reason=command.interrupt.reason or "client_interrupt",
                        include_ack=True,
                    ):
                        yield event
                elif kind == "avatar_action":
                    async for event in self._run_action(runtime, command):
                        yield event
                elif kind == "control" and command.control.type == common_pb2.AvatarControl.CLOSE:
                    event = await self._publish(
                        runtime,
                        orchestrator_pb2.OrchestratorEvent(
                            context=command.context,
                            session_ended=orchestrator_pb2.SessionEndedEvent(
                                reason=command.control.reason
                            ),
                        ),
                    )
                    yield event
                    await self.state.stop_session(runtime.session_id)
                else:
                    await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "unsupported command")
            except AvaStackError as error:
                await abort_avastack(context, error)

    async def IngestAudio(self, request_iterator, context):  # noqa: N802
        """音频摄入：获取 ASR 租约、流式转发并处理转写与打断（barge-in）。"""
        if self.clients is None:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "model clients unavailable")
        iterator = request_iterator.__aiter__()
        try:
            first = await anext(iterator)
        except StopAsyncIteration:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "audio stream is empty")
        runtime = await self.state.get(first.context.session_id)
        if (
            runtime.pipeline.input_mode is not InputMode.LIVE_AUDIO
            or runtime.pipeline.conversation_mode is not ConversationMode.LLM_CHAT
            or runtime.pipeline.speech_output_mode is not SpeechOutputMode.TTS
        ):
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "pipeline does not use ASR")

        stream_id = first.stream_id or f"asr-{runtime.session_id}"
        stream_context = self._turn_context(first.context, runtime.generation)
        binding = await self.clients.scheduler.AcquireResources(
            scheduler_pb2.AcquireResourcesRequest(
                context=stream_context,
                scope=common_pb2.LEASE_SCOPE_STREAM,
                scope_id=stream_id,
                tenant_id=runtime.tenant_id,
                idempotency_key=stream_id,
                requirements=[
                    scheduler_pb2.ResourceRequirement(kind=scheduler_pb2.RESOURCE_KIND_ASR)
                ],
            ),
            metadata=(("x-service-instance-id", "static-orchestrator"),),
        )
        endpoint = next(
            item.endpoint.endpoint
            for item in binding.resources
            if item.kind == scheduler_pb2.RESOURCE_KIND_ASR
        )

        async def asr_requests() -> AsyncIterator[asr_pb2.AsrStreamRequest]:
            yield asr_pb2.AsrStreamRequest(
                start=asr_pb2.AsrStart(
                    context=stream_context,
                    stream_id=stream_id,
                    language="zh-CN",
                    audio_format=_asr_format(),
                )
            )
            yield asr_pb2.AsrStreamRequest(audio=first)
            async for chunk in iterator:
                yield asr_pb2.AsrStreamRequest(audio=chunk)
            yield asr_pb2.AsrStreamRequest(
                control=asr_pb2.AsrControl(type=asr_pb2.AsrControl.END_OF_STREAM)
            )

        try:
            async for event in self.clients.asr(endpoint).Recognize(asr_requests()):
                event_kind = event.WhichOneof("event")
                if (
                    event_kind == "speech_boundary"
                    and event.speech_boundary.type == asr_pb2.SpeechBoundary.SPEECH_START
                    and runtime.active_turn_id is not None
                ):
                    await self._interrupt(
                        runtime,
                        stream_context,
                        event_id=f"barge-in:{stream_id}:{event.utterance_id}:{event.revision}",
                        reason="speech_start",
                        include_ack=False,
                    )
                if event_kind != "transcript":
                    continue
                current_context = self._turn_context(event.context, runtime.generation)
                await self._publish(
                    runtime,
                    orchestrator_pb2.OrchestratorEvent(
                        context=current_context,
                        asr_transcript=orchestrator_pb2.AsrTranscriptEvent(
                            utterance_id=event.utterance_id,
                            revision=event.revision,
                            text=event.transcript.text,
                            is_final=event.transcript.is_final,
                        ),
                    ),
                )
                if not event.transcript.is_final:
                    continue
                accepted = await self.state.accept_transcript(
                    runtime.session_id,
                    event_id=f"asr:{event.utterance_id}:{event.revision}",
                    text=event.transcript.text,
                )
                transcript_event_id = f"asr:{event.utterance_id}:{event.revision}"
                if await self.state.claim_side_effect(
                    runtime.session_id, event_id=transcript_event_id
                ):
                    await self._publish(
                        runtime,
                        _turn_event(
                            self._turn_context(event.context, int(accepted["generation"])),
                            str(accepted["turn_id"]),
                            common_pb2.TURN_STATUS_READY,
                            text=event.transcript.text,
                        ),
                    )
                    await self._start_turn(
                        runtime,
                        event.context,
                        accepted,
                        prompt=event.transcript.text,
                    )
        finally:
            await self.clients.scheduler.ReleaseLease(
                scheduler_pb2.ReleaseLeaseRequest(
                    context=stream_context,
                    lease_id=binding.lease_id,
                )
            )
        return empty_pb2.Empty()

    async def SubscribeEvents(self, request, context):  # noqa: N802
        """订阅会话事件流（校验租户后按 after_event_id 续传）。"""
        runtime = await self.state.get(request.session_id)
        if request.context.tenant_id and request.context.tenant_id != runtime.tenant_id:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "tenant does not own session")
        async for event in runtime.events.subscribe(request.after_event_id):
            yield event

    async def StopSession(self, request, context):  # noqa: N802
        """停止会话：发布结束事件并清理运行态（幂等）。"""
        try:
            runtime = await self.state.get(request.session_id)
        except AvaStackError:
            return empty_pb2.Empty()
        await self._publish(
            runtime,
            orchestrator_pb2.OrchestratorEvent(
                context=request.context,
                session_ended=orchestrator_pb2.SessionEndedEvent(reason=request.reason),
            ),
        )
        await self.state.stop_session(request.session_id)
        return empty_pb2.Empty()

    async def _start_turn(
        self,
        runtime: SessionRuntime,
        request_context: common_pb2.RequestContext,
        accepted: dict[str, object],
        *,
        prompt: str,
    ) -> None:
        """启动回合后台任务并绑定到会话运行态（供打断取消）。"""
        turn_id = str(accepted["turn_id"])
        task = asyncio.create_task(
            self._run_turn_guarded(runtime, request_context, accepted, prompt=prompt),
            name=f"turn-{runtime.session_id}-{turn_id}",
        )
        await self.state.bind_turn_task(runtime.session_id, turn_id=turn_id, task=task)

    async def _run_turn_guarded(
        self,
        runtime: SessionRuntime,
        request_context: common_pb2.RequestContext,
        accepted: dict[str, object],
        *,
        prompt: str,
    ) -> None:
        """回合任务守卫：捕获异常并发布 TURN_FAILED 事件。"""
        try:
            await self._run_turn(runtime, request_context, accepted, prompt=prompt)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._publish(
                runtime,
                _turn_event(
                    self._turn_context(request_context, int(accepted["generation"])),
                    str(accepted["turn_id"]),
                    common_pb2.TURN_STATUS_FAILED,
                    text=str(error),
                ),
            )

    async def _run_turn(
        self,
        runtime: SessionRuntime,
        request_context: common_pb2.RequestContext,
        accepted: dict[str, object],
        *,
        prompt: str,
    ) -> None:
        """执行回合：获取租约、LLM 生成、TTS 合成、驱动 Avatar、释放租约。"""
        if self.clients is None:
            return
        turn_id = str(accepted["turn_id"])
        generation = int(accepted["generation"])
        call_context = self._turn_context(request_context, generation)
        requirements = [scheduler_pb2.ResourceRequirement(kind=scheduler_pb2.RESOURCE_KIND_TTS)]
        if runtime.pipeline.conversation_mode is ConversationMode.LLM_CHAT:
            requirements.insert(
                0, scheduler_pb2.ResourceRequirement(kind=scheduler_pb2.RESOURCE_KIND_LLM)
            )
        binding = await self.clients.scheduler.AcquireResources(
            scheduler_pb2.AcquireResourcesRequest(
                context=call_context,
                scope=common_pb2.LEASE_SCOPE_TASK,
                scope_id=turn_id,
                tenant_id=runtime.tenant_id,
                idempotency_key=turn_id,
                requirements=requirements,
            ),
            metadata=(("x-service-instance-id", "static-orchestrator"),),
        )
        released = False
        try:
            reply = prompt
            if runtime.pipeline.conversation_mode is ConversationMode.LLM_CHAT:
                await self._publish(
                    runtime,
                    _turn_event(call_context, turn_id, common_pb2.TURN_STATUS_THINKING),
                )
                deltas: list[str] = []
                llm_request = llm_pb2.GenerateRequest(
                    context=call_context,
                    generation_id=f"{turn_id}:{generation}",
                    model_group="test",
                    messages=[
                        llm_pb2.ChatMessage(role=item["role"], content=item["content"])
                        for item in runtime.history
                    ],
                )
                async for event in self.clients.llm.Generate(llm_request):
                    if event.WhichOneof("payload") == "text_delta":
                        deltas.append(event.text_delta)
                reply = "".join(deltas)

            await self._publish(
                runtime,
                _turn_event(
                    call_context,
                    turn_id,
                    common_pb2.TURN_STATUS_SYNTHESIZING,
                    text=reply,
                ),
            )
            chunks = self.clients.tts.Synthesize(
                tts_pb2.SynthesizeRequest(
                    context=call_context,
                    synthesis_id=f"{turn_id}:{generation}",
                    voice_id=runtime.pipeline.voice_id or "test-voice",
                    text=reply,
                    speaking_rate=1.0,
                    target_audio_format=common_pb2.AudioFormat(
                        encoding=common_pb2.AudioFormat.PCM_S16LE,
                        sample_rate_hz=24_000,
                        channels=1,
                        frame_duration_ms=20,
                    ),
                )
            )

            async def drive_requests() -> AsyncIterator[avatar_pb2.AvatarDriveRequest]:
                async for chunk in chunks:
                    yield avatar_pb2.AvatarDriveRequest(audio=chunk)

            await self._publish(
                runtime,
                _turn_event(
                    call_context,
                    turn_id,
                    common_pb2.TURN_STATUS_SPEAKING,
                    text=reply,
                ),
            )
            avatar = self.clients.avatar(runtime.avatar_endpoint)
            async for _ in avatar.Drive(drive_requests(), metadata=(("x-audio-source", "TTS"),)):
                pass
            await self.clients.scheduler.ReleaseLease(
                scheduler_pb2.ReleaseLeaseRequest(
                    context=call_context, lease_id=binding.lease_id
                )
            )
            released = True
            if await self.state.complete_turn(runtime.session_id, turn_id=turn_id, text=reply):
                await self._publish(
                    runtime,
                    _turn_event(
                        call_context,
                        turn_id,
                        common_pb2.TURN_STATUS_COMPLETED,
                        text=reply,
                    ),
                )
        except asyncio.CancelledError:
            raise
        finally:
            if not released:
                await self.clients.scheduler.ReleaseLease(
                    scheduler_pb2.ReleaseLeaseRequest(
                        context=call_context, lease_id=binding.lease_id
                    )
                )

    async def _interrupt(
        self,
        runtime: SessionRuntime,
        request_context: common_pb2.RequestContext,
        *,
        event_id: str,
        reason: str,
        include_ack: bool,
    ) -> list[orchestrator_pb2.OrchestratorEvent]:
        """打断：取消回合、驱动 Avatar 中断、发布取消与确认事件。"""
        result = await self.state.interrupt(runtime.session_id, event_id=event_id)
        generation = int(result["generation"])
        call_context = self._turn_context(request_context, generation)
        if not await self.state.claim_side_effect(runtime.session_id, event_id=event_id):
            if not include_ack:
                return []
            return [
                orchestrator_pb2.OrchestratorEvent(
                    context=call_context,
                    interrupt_ack=orchestrator_pb2.InterruptAck(
                        generation=generation,
                        force_flushed=True,
                    ),
                )
            ]
        avatar = self.clients.avatar(runtime.avatar_endpoint) if self.clients else None
        if avatar is not None:

            async def control_requests():
                yield avatar_pb2.AvatarDriveRequest(
                    control=common_pb2.AvatarControl(
                        type=common_pb2.AvatarControl.INTERRUPT,
                        generation=generation,
                        reason=reason,
                    )
                )

            async for _ in avatar.Drive(
                control_requests(), metadata=(("x-session-id", runtime.session_id),)
            ):
                pass
        published = [
            await self._publish(
                runtime,
                _turn_event(
                    call_context,
                    str(result["interrupted_turn_id"]),
                    common_pb2.TURN_STATUS_CANCELLED,
                ),
            )
        ]
        if include_ack:
            published.append(
                await self._publish(
                    runtime,
                    orchestrator_pb2.OrchestratorEvent(
                        context=call_context,
                        interrupt_ack=orchestrator_pb2.InterruptAck(
                            generation=generation,
                            force_flushed=True,
                        ),
                    ),
                )
            )
        return published

    async def _run_action(self, runtime: SessionRuntime, command):
        """执行数字人动作：经 Avatar.Drive 下发并转发结果事件（FR-035）。"""
        action = command.avatar_action.action
        if not await self.state.claim_side_effect(
            runtime.session_id, event_id=command.avatar_action.client_event_id
        ):
            yield orchestrator_pb2.OrchestratorEvent(
                context=command.context,
                action_completed=common_pb2.AvatarActionCompleted(
                    action_id=action.action_id,
                    state=common_pb2.AVATAR_ACTION_STATE_COMPLETED,
                ),
            )
            return
        if self.clients is None:
            event = orchestrator_pb2.OrchestratorEvent(
                context=command.context,
                action_accepted=common_pb2.AvatarActionAccepted(
                    action_id=action.action_id,
                    state=common_pb2.AVATAR_ACTION_STATE_ACCEPTED,
                ),
            )
            yield await self._publish(runtime, event)
            return

        async def action_requests():
            yield avatar_pb2.AvatarDriveRequest(action=action)

        avatar = self.clients.avatar(runtime.avatar_endpoint)
        async for result in avatar.Drive(action_requests()):
            response = orchestrator_pb2.OrchestratorEvent(context=command.context)
            result_type = result.WhichOneof("event")
            if result_type == "action_accepted":
                response.action_accepted.CopyFrom(result.action_accepted)
            elif result_type == "action_rejected":
                response.action_rejected.CopyFrom(result.action_rejected)
            elif result_type == "action_completed":
                response.action_completed.CopyFrom(result.action_completed)
            else:
                continue
            yield await self._publish(runtime, response)

    @staticmethod
    async def _publish(runtime: SessionRuntime, event):
        """把事件写入会话事件日志（静态方法，仅作语义封装）。"""
        return await runtime.events.publish(event)

    @staticmethod
    def _turn_context(source: common_pb2.RequestContext, generation: int):
        """复制请求上下文并把 generation 替换为目标代次。"""
        result = common_pb2.RequestContext()
        result.CopyFrom(source)
        result.generation = generation
        return result


def _asr_format() -> common_pb2.AudioFormat:
    """ASR 输入音频格式：16 kHz 单声道 16-bit PCM，20ms 帧。"""
    return common_pb2.AudioFormat(
        encoding=common_pb2.AudioFormat.PCM_S16LE,
        sample_rate_hz=16_000,
        channels=1,
        frame_duration_ms=20,
    )


def _turn_event(
    context: common_pb2.RequestContext,
    turn_id: str,
    status: int,
    *,
    text: str = "",
) -> orchestrator_pb2.OrchestratorEvent:
    """构造 Turn 状态事件（turn_state）。"""
    return orchestrator_pb2.OrchestratorEvent(
        context=context,
        turn_state=orchestrator_pb2.TurnStateEvent(
            turn_id=turn_id,
            status=status,
            text=text,
            generation=context.generation,
        ),
    )


async def main() -> None:
    """加载配置、装配 servicer 并启动 gRPC 服务；进程入口。"""
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    state = OrchestratorState()
    clients = ModelClients(config)
    servicer = OrchestratorServicer(state, clients)
    bind = os.environ.get("AVASTACK_BIND", config.scheduler.bindings.orchestrator)

    def register(server: grpc.aio.Server) -> None:
        orchestrator_pb2_grpc.add_OrchestratorServiceServicer_to_server(servicer, server)

    try:
        await serve_grpc(
            bind=bind,
            service_name="avastack.v1.OrchestratorService",
            register=register,
        )
    finally:
        await clients.close()


if __name__ == "__main__":
    asyncio.run(main())
