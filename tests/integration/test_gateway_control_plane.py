from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import grpc
import httpx
import pytest
import yaml
from xavatar.v1 import (
    avatar_pb2_grpc,
    orchestrator_pb2_grpc,
    scheduler_pb2_grpc,
    session_directory_pb2_grpc,
)
from xavatar_avatar.core import AvatarState
from xavatar_avatar.server import AvatarServicer
from xavatar_directory.server import DirectoryServicer
from xavatar_directory.store import MemoryDirectory
from xavatar_gateway.app import create_app
from xavatar_orchestrator.server import OrchestratorServicer
from xavatar_orchestrator.state import OrchestratorState
from xavatar_scheduler.core import StaticScheduler
from xavatar_scheduler.server import SchedulerServicer

ROOT = Path(__file__).parents[2]


class FakeMediaAdapter:
    async def negotiate(self, session_id: str, *, sdp_type: str, sdp: str):
        return "answer", f"answer-for-{session_id}"

    async def close(self, session_id: str) -> None:
        return None


async def start_server(register: Callable[[grpc.aio.Server], None]):
    server = grpc.aio.server()
    register(server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    return server, f"127.0.0.1:{port}"


@pytest.mark.asyncio
async def test_gateway_create_text_event_query_and_close(tmp_path: Path) -> None:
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
