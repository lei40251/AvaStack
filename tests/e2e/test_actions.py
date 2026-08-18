"""AVATAR_ACTION 显式动作的端到端测试（TEST-E2E-018，FR-035）。

需要运行中的 dev-mock（或 livekit）Profile（AVASTACK_E2E_BASE_URL）。
验证浏览器/客户端经 Gateway 提交显式动作时的契约：
- 同一 client_event_id 的重复提交只产生一次 ack 与 completed（幂等）；
- 白名单外动作返回明确的 action.rejected（能力不足不静默忽略）。
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid

import httpx
import pytest

BASE_URL = os.environ.get("AVASTACK_E2E_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="running mock profile is required")


async def collect_action_events(
    client: httpx.AsyncClient,
    session_id: str,
    action_id: str,
    terminal: str = "action.completed",
) -> list[str]:
    """订阅 Session SSE 事件流，收集指定 action_id 的全部事件名。

    从 Last-Event-ID: 0 开始读取，忽略其他动作的事件，直到出现
    terminal 事件（默认 action.completed）即返回事件名列表；
    用于断言动作生命周期（ack -> completed / rejected）。
    """
    names: list[str] = []
    async with client.stream(
        "GET",
        f"/api/v1/sessions/{session_id}/events",
        headers={"Authorization": "Bearer dev-token", "Last-Event-ID": "0"},
    ) as stream:
        event_name = ""
        async for line in stream.aiter_lines():
            if line.startswith("event: "):
                event_name = line.removeprefix("event: ")
            elif line.startswith("data: "):
                payload = json.loads(line.removeprefix("data: "))
                if payload.get("payload", {}).get("action_id") != action_id:
                    continue
                names.append(event_name)
                if event_name == terminal:
                    return names
    return names


@pytest.mark.asyncio
async def test_action_client_event_is_idempotent_and_invalid_action_is_rejected() -> None:
    """动作事件幂等与非法动作拒绝（TEST-E2E-018，FR-035）。

    流程：创建文本 Session -> 提交两次完全相同（同 client_event_id）的
    wave 动作，断言两次都返回 202，但 SSE 中 action.ack 与
    action.completed 各只出现一次（重复 action_id 只执行一次）；
    再提交白名单外的 dance 动作，断言只收到 action.rejected
    （不支持时明确拒绝，不静默忽略）。
    """
    headers = {"Authorization": "Bearer dev-token"}
    session_id: str | None = None
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        try:
            created = await client.post(
                "/api/v1/sessions",
                headers={**headers, "Idempotency-Key": f"actions-{uuid.uuid4()}"},
                json={
                    "character_id": "test-character",
                    "source_type": "service",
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
            assert created.status_code == 201, created.text
            session_id = created.json()["session_id"]
            action_id = f"wave-{uuid.uuid4()}"
            event_id = f"action-{uuid.uuid4()}"
            action = {
                "event": "AVATAR_ACTION",
                "client_event_id": event_id,
                "action": {
                    "action_id": action_id,
                    "channel": "gesture",
                    "name": "wave",
                    "intensity": 0.8,
                    "duration_ms": 300,
                    "interrupt_policy": "replace",
                },
            }
            collector = asyncio.create_task(collect_action_events(client, session_id, action_id))
            first = await client.post(
                f"/api/v1/sessions/{session_id}/events", headers=headers, json=action
            )
            second = await client.post(
                f"/api/v1/sessions/{session_id}/events", headers=headers, json=action
            )
            assert first.status_code == second.status_code == 202
            names = await asyncio.wait_for(collector, timeout=10)
            assert names.count("action.ack") == 1
            assert names.count("action.completed") == 1

            unsupported = {**action, "client_event_id": f"bad-{uuid.uuid4()}"}
            unsupported["action"] = {
                **action["action"],
                "action_id": f"bad-{uuid.uuid4()}",
                "name": "dance",
            }
            rejected = await client.post(
                f"/api/v1/sessions/{session_id}/events", headers=headers, json=unsupported
            )
            assert rejected.status_code == 202, rejected.text
            rejected_names = await asyncio.wait_for(
                collect_action_events(
                    client,
                    session_id,
                    unsupported["action"]["action_id"],
                    terminal="action.rejected",
                ),
                timeout=10,
            )
            assert rejected_names == ["action.rejected"]
        finally:
            if session_id is not None:
                closed = await client.delete(f"/api/v1/sessions/{session_id}", headers=headers)
                assert closed.status_code in {202, 204}, closed.text
