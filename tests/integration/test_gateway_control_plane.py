"""Gateway 控制面的进程内集成测试（TEST-E2E-005，FR-001/003/022）。

在内存中启动 Avatar/Orchestrator/Scheduler/Directory 四个 gRPC 服务
与 FastAPI Gateway，用 ASGI 传输的 httpx 客户端走真实 HTTP 路径，
验证 Gateway 的 CORS、Session 生命周期（创建/幂等创建/查询/关闭）、
TEXT_INPUT 事件提交，以及 Idempotency-Key 幂等语义（重复创建/重试
不产生双 Session）。
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import grpc
import httpx
import pytest
import yaml
from avastack.v1 import (
    avatar_pb2_grpc,
    orchestrator_pb2_grpc,
    scheduler_pb2_grpc,
    session_directory_pb2_grpc,
)
from avastack_avatar.core import AvatarState
from avastack_avatar.server import AvatarServicer
from avastack_directory.server import DirectoryServicer
from avastack_directory.store import MemoryDirectory
from avastack_gateway.app import create_app
from avastack_orchestrator.server import OrchestratorServicer
from avastack_orchestrator.state import OrchestratorState
from avastack_scheduler.core import StaticScheduler
from avastack_scheduler.server import SchedulerServicer

ROOT = Path(__file__).parents[2]


class FakeMediaAdapter:
    """测试用假媒体适配器：协商返回确定性的假 SDP answer，关闭为空操作。"""
    async def negotiate(self, session_id: str, *, sdp_type: str, sdp: str):
        return "answer", f"answer-for-{session_id}"

    async def close(self, session_id: str) -> None:
        return None


async def start_server(register: Callable[[grpc.aio.Server], None]):
    """在随机空闲端口启动一个内存 gRPC 服务，返回服务实例与端点地址。

    register 回调负责把具体 Servicer 注册到服务上。
    """
    server = grpc.aio.server()
    register(server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    return server, f"127.0.0.1:{port}"


@pytest.mark.asyncio
async def test_gateway_create_text_event_query_and_close(tmp_path: Path) -> None:
    """Gateway 控制面全流程：CORS、创建、幂等、事件、查询、关闭。

    流程：CORS 预检（允许 localhost:5173 与 authorization/idempotency-key
    请求头）-> 创建文本 Session 断言 201/ACTIVE -> 用同一
    Idempotency-Key 重复创建断言返回同一 session_id（幂等，对应
    TEST-E2E-005）-> 提交 TEXT_INPUT 断言 202 -> GET 断言返回的
    pipeline 与创建时一致（PipelineSpec 冻结，FR-032）-> DELETE
    断言 202/TERMINATED。
    """
    avatar_server, avatar_endpoint = await start_server(
        lambda server: avatar_pb2_grpc.add_AvatarWorkerServiceServicer_to_server(
            AvatarServicer(AvatarState(), FakeMediaAdapter()), server
        )
    )
    orchestrator_server, orchestrator_endpoint = await start_server(
        lambda server: orchestrator_pb2_grpc.add_OrchestratorServiceServicer_to_server(
            OrchestratorServicer(OrchestratorState()), server
        )
    )
    scheduler = StaticScheduler({"avatar": avatar_endpoint, "orchestrator": orchestrator_endpoint})
    scheduler_server, scheduler_endpoint = await start_server(
        lambda server: scheduler_pb2_grpc.add_ResourceSchedulerServiceServicer_to_server(
            SchedulerServicer(scheduler), server
        )
    )
    directory_server, directory_endpoint = await start_server(
        lambda server: session_directory_pb2_grpc.add_SessionDirectoryServiceServicer_to_server(
            DirectoryServicer(MemoryDirectory()), server
        )
    )
    servers = [avatar_server, orchestrator_server, scheduler_server, directory_server]

    profile = yaml.safe_load(
        (ROOT / "config/profiles/dev-wsl-mock.yaml").read_text(encoding="utf-8")
    )
    profile["scheduler"]["bindings"]["avatar"] = avatar_endpoint
    profile["scheduler"]["bindings"]["orchestrator"] = orchestrator_endpoint
    profile["services"]["scheduler"] = scheduler_endpoint
    profile["services"]["session_directory"] = directory_endpoint
    config_path = tmp_path / "profile.yaml"
    config_path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    app = create_app(config_path)

    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                preflight = await client.options(
                    "/api/v1/sessions",
                    headers={
                        "Origin": "http://localhost:5173",
                        "Access-Control-Request-Method": "POST",
                        "Access-Control-Request-Headers": "authorization,idempotency-key",
                    },
                )
                assert preflight.status_code == 200
                assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"

                response = await client.post(
                    "/api/v1/sessions",
                    headers={
                        "Authorization": "Bearer dev-token",
                        "Idempotency-Key": "create-1",
                    },
                    json={
                        "character_id": "test-character",
                        "language": "zh-CN",
                        "source_type": "browser",
                        "pipeline": {
                            "input_mode": "text",
                            "conversation_mode": "bypass",
                            "speech_output_mode": "tts",
                            "motion_mode": "manual",
                            "voice_id": "test-voice",
                        },
                        "client_capabilities": {"webrtc": True},
                    },
                )
                assert response.status_code == 201, response.text
                session = response.json()
                session_id = session["session_id"]
                assert session["status"] == "ACTIVE"

                duplicate = await client.post(
                    "/api/v1/sessions",
                    headers={
                        "Authorization": "Bearer dev-token",
                        "Idempotency-Key": "create-1",
                    },
                    json={
                        "character_id": "test-character",
                        "source_type": "browser",
                        "pipeline": {
                            "input_mode": "text",
                            "conversation_mode": "bypass",
                            "speech_output_mode": "tts",
                            "motion_mode": "manual",
                            "voice_id": "test-voice",
                        },
                        "client_capabilities": {},
                    },
                )
                assert duplicate.status_code == 201
                assert duplicate.json()["session_id"] == session_id

                event = await client.post(
                    f"/api/v1/sessions/{session_id}/events",
                    headers={"Authorization": "Bearer dev-token"},
                    json={
                        "event": "TEXT_INPUT",
                        "client_event_id": "text-1",
                        "text": "你好",
                    },
                )
                assert event.status_code == 202, event.text

                queried = await client.get(
                    f"/api/v1/sessions/{session_id}",
                    headers={"Authorization": "Bearer dev-token"},
                )
                assert queried.status_code == 200
                assert queried.json()["pipeline"] == session["pipeline"]

                closed = await client.delete(
                    f"/api/v1/sessions/{session_id}",
                    headers={"Authorization": "Bearer dev-token"},
                )
                assert closed.status_code == 202, closed.text
                assert closed.json()["status"] == "TERMINATED"
    finally:
        for server in servers:
            await server.stop(None)
