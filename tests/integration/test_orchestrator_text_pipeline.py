"""Orchestrator 文本驱动的 Turn 流水线集成测试（TEST-CT-022，FR-003/034）。

在内存中启动 Avatar/LLM/TTS/Scheduler/Orchestrator 五个 gRPC 服务，
验证 TEXT_INPUT 正式生产入口（FR-034）：
- BYPASS：文本直接进入 TTS 播报（不调用 LLM）；
- LLM_CHAT：文本先进入 LLM 再 TTS 合成；
两者都不创建 ASR 流；TTS PCM 必须驱动 Avatar（audio_source=TTS），
Turn 状态机 READY -> SYNTHESIZING -> SPEAKING -> COMPLETED，结束后
全部租约释放。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import grpc
import pytest
import yaml
from avastack.v1 import (
    avatar_pb2_grpc,
    common_pb2,
    llm_pb2_grpc,
    orchestrator_pb2,
    orchestrator_pb2_grpc,
    scheduler_pb2,
    scheduler_pb2_grpc,
    tts_pb2_grpc,
)
from avastack_avatar.core import AvatarState
from avastack_avatar.server import AvatarServicer
from avastack_common.pipeline import PipelineSpec
from avastack_common.proto import pipeline_to_proto
from avastack_orchestrator.server import ModelClients, OrchestratorServicer
from avastack_orchestrator.state import OrchestratorState
from avastack_scheduler.core import StaticScheduler
from avastack_scheduler.server import SchedulerServicer
from llm_service.server import LlmServicer
from tts_service.server import TtsServicer

ROOT = Path(__file__).parents[2]


class FakeMediaAdapter:
    """测试用假媒体适配器：仅提供 close，不建立真实媒体传输。"""
    async def close(self, session_id: str) -> None:
        return None


async def start_server(register: Callable[[grpc.aio.Server], None]):
    """在随机空闲端口启动内存 gRPC 服务，返回 (server, endpoint)。"""
    server = grpc.aio.server()
    register(server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    return server, f"127.0.0.1:{port}"


def context(session_id: str) -> common_pb2.RequestContext:
    """构造携带指定 session_id 的公共请求上下文。"""
    return common_pb2.RequestContext(
        request_id="req-1",
        trace_id="trace-1",
        tenant_id="tenant-1",
        session_id=session_id,
        generation=1,
    )


@pytest.mark.parametrize(
    ("conversation_mode", "expected_text"),
    [
        ("BYPASS", "请播报"),
        ("LLM_CHAT", "你好，很高兴见到你。"),
    ],
)
@pytest.mark.asyncio
async def test_text_pipeline_drives_tts_pcm_to_avatar(
    tmp_path: Path, conversation_mode: str, expected_text: str
) -> None:
    """文本 Pipeline 驱动 TTS PCM 到 Avatar（TEST-CT-022，FR-003/034）。

    参数化 BYPASS（期望“请播报”）与 LLM_CHAT（期望 LLM 确定性回复）。
    流程：启动五服务 -> StartSession 绑定 Avatar -> 经 SessionEvents
    提交 TEXT_INPUT -> 订阅 Turn 事件，断言状态序列 READY ->
    SYNTHESIZING -> SPEAKING -> COMPLETED，终态文本与期望一致 ->
    断言 Avatar 会话音频源为 TTS 且收到 3 段 PCM（last_audio_sequence=3）
    -> 断言调度器租约全部释放（_leases 为空，无租约泄漏）。
    """
    avatar_state = AvatarState()
    avatar_server, avatar_endpoint = await start_server(
        lambda server: avatar_pb2_grpc.add_AvatarWorkerServiceServicer_to_server(
            AvatarServicer(avatar_state, FakeMediaAdapter()), server
        )
    )
    llm_server, llm_endpoint = await start_server(
        lambda server: llm_pb2_grpc.add_LlmServiceServicer_to_server(LlmServicer(), server)
    )
    tts_server, tts_endpoint = await start_server(
        lambda server: tts_pb2_grpc.add_TtsServiceServicer_to_server(TtsServicer(), server)
    )
    scheduler = StaticScheduler(
        {"llm": llm_endpoint, "tts": tts_endpoint, "avatar": avatar_endpoint}
    )
    scheduler_server, scheduler_endpoint = await start_server(
        lambda server: scheduler_pb2_grpc.add_ResourceSchedulerServiceServicer_to_server(
            SchedulerServicer(scheduler), server
        )
    )
    servers = [avatar_server, llm_server, tts_server, scheduler_server]

    profile = yaml.safe_load(
        (ROOT / "config/profiles/dev-wsl-mock.yaml").read_text(encoding="utf-8")
    )
    profile["scheduler"]["bindings"].update(
        {"avatar": avatar_endpoint, "llm": llm_endpoint, "tts": tts_endpoint}
    )
    profile["services"]["scheduler"] = scheduler_endpoint
    config_path = tmp_path / "profile.yaml"
    config_path.write_text(yaml.safe_dump(profile), encoding="utf-8")

    from avastack_common.config import load_config

    clients = ModelClients(load_config(config_path))
    orchestrator_state = OrchestratorState()
    orchestrator_server, orchestrator_endpoint = await start_server(
        lambda server: orchestrator_pb2_grpc.add_OrchestratorServiceServicer_to_server(
            OrchestratorServicer(orchestrator_state, clients), server
        )
    )
    servers.append(orchestrator_server)
    session_id = f"session-{conversation_mode.lower()}"
    pipeline = PipelineSpec(
        input_mode="TEXT",
        conversation_mode=conversation_mode,
        speech_output_mode="TTS",
        motion_mode="MANUAL",
        voice_id="test-voice",
    )
    avatar_session = await avatar_state.create(session_id, pipeline)
    channel = grpc.aio.insecure_channel(orchestrator_endpoint)
    stub = orchestrator_pb2_grpc.OrchestratorServiceStub(channel)
    binding = scheduler_pb2.ResourceBindings(
        resources=[
            scheduler_pb2.BoundResource(
                kind=scheduler_pb2.RESOURCE_KIND_AVATAR,
                endpoint=common_pb2.InstanceEndpoint(endpoint=avatar_endpoint),
            )
        ]
    )

    async def commands() -> AsyncIterator[orchestrator_pb2.OrchestratorCommand]:
        yield orchestrator_pb2.OrchestratorCommand(
            context=context(session_id),
            text_input=orchestrator_pb2.TextInputCommand(client_event_id="text-1", text="请播报"),
        )

    try:
        await stub.StartSession(
            orchestrator_pb2.StartSessionRequest(
                context=context(session_id),
                session_id=session_id,
                pipeline_spec=pipeline_to_proto(pipeline),
                avatar_binding=binding,
                avatar_session_id=session_id,
                expected_generation=1,
            )
        )
        async def collect_turn_events():
            events = []
            request = orchestrator_pb2.SubscribeEventsRequest(
                context=context(session_id), session_id=session_id, after_event_id=1
            )
            async for event in stub.SubscribeEvents(request):
                events.append(event)
                if (
                    event.WhichOneof("event") == "turn_state"
                    and event.turn_state.status == common_pb2.TURN_STATUS_COMPLETED
                ):
                    return events
            return events

        collector = asyncio.create_task(collect_turn_events())
        accepted_events = [event async for event in stub.SessionEvents(commands())]
        assert accepted_events[0].turn_state.status == common_pb2.TURN_STATUS_READY
        events = await asyncio.wait_for(collector, timeout=5)
        statuses = [event.turn_state.status for event in events]
        assert statuses[0] == common_pb2.TURN_STATUS_READY
        assert common_pb2.TURN_STATUS_SYNTHESIZING in statuses
        assert common_pb2.TURN_STATUS_SPEAKING in statuses
        assert statuses[-1] == common_pb2.TURN_STATUS_COMPLETED
        assert events[-1].turn_state.text == expected_text
        assert avatar_session.audio_source == "TTS"
        assert avatar_session.last_audio_sequence == 3
        assert scheduler._leases == {}
    finally:
        await channel.close()
        await clients.close()
        for server in servers:
            await server.stop(None)
