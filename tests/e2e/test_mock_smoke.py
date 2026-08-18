"""Mock Profile 的端到端冒烟测试（TEST-E2E-000/001，FR-001/002/013）。

需要运行中的 dev-mock Profile。单条用例覆盖完整冒烟路径：
创建 Session（ACTIVE）-> WebRTC 音视频轨接收 -> TEXT_INPUT 触发
SSE 事件（turn.state、session.state、COMPLETED）-> AVATAR_ACTION 完成
-> 查询 -> 关闭。同时验证 FR-001 的 create/query/close 生命周期与
FR-022 的 SSE 下行事件。
"""
from __future__ import annotations

import asyncio
import os
import uuid

import httpx
import pytest
from aiortc import RTCPeerConnection, RTCSessionDescription
from av import AudioFrame, VideoFrame
from avastack_avatar.media import TestAudioTrack as AvatarTestAudioTrack

BASE_URL = os.environ.get("AVASTACK_E2E_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="running dev-mock profile is required")


@pytest.mark.asyncio
async def test_running_mock_profile_session_webrtc_text_sse_and_close() -> None:
    """完整 Mock Profile 冒烟：Session 生命周期 + WebRTC + SSE + 动作 + 关闭。

    流程：创建 TEXT + LLM_CHAT + TTS Session 并断言 201/ACTIVE ->
    WebRTC 协商后收到音频与视频轨（AudioFrame/VideoFrame）-> 提交
    TEXT_INPUT 并经 SSE 断言事件序列含 session.state、turn.state
    至少 4 次、最终到达 status=COMPLETED -> 提交 wave 动作并经 SSE
    收到 action.completed -> GET 查询仍为 ACTIVE -> DELETE 关闭。
    对应 TEST-E2E-000/001（FR-001/002/013/022）。
    """
    peer = RTCPeerConnection()
    tracks: dict[str, object] = {}
    received = asyncio.Event()
    session_id: str | None = None

    @peer.on("track")
    def on_track(track) -> None:
        tracks[track.kind] = track
        if {"audio", "video"}.issubset(tracks):
            received.set()

    headers = {"Authorization": "Bearer dev-token"}
    timeout = httpx.Timeout(20, read=30)
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=timeout) as client:
        try:
            response = await client.post(
                "/api/v1/sessions",
                headers={**headers, "Idempotency-Key": f"smoke-{uuid.uuid4()}"},
                json={
                    "character_id": "test-character",
                    "language": "zh-CN",
                    "source_type": "browser",
                    "pipeline": {
                        "input_mode": "text",
                        "conversation_mode": "llm_chat",
                        "speech_output_mode": "tts",
                        "motion_mode": "manual",
                        "voice_id": "test-voice",
                    },
                    "client_capabilities": {
                        "webrtc": True,
                        "video_codecs": ["VP8"],
                        "audio_codecs": ["opus"],
                    },
                },
            )
            assert response.status_code == 201, response.text
            session = response.json()
            session_id = session["session_id"]
            assert session["status"] == "ACTIVE"

            peer.addTrack(AvatarTestAudioTrack())
            peer.addTransceiver("video", direction="recvonly")
            offer = await peer.createOffer()
            await peer.setLocalDescription(offer)
            local = peer.localDescription
            assert local is not None
            answer = await client.post(
                f"/api/v1/sessions/{session_id}/webrtc/offer",
                headers=headers,
                json={"type": "offer", "sdp": local.sdp, "ice_restart": False},
            )
            assert answer.status_code == 200, answer.text
            await peer.setRemoteDescription(
                RTCSessionDescription(sdp=answer.json()["sdp"], type=answer.json()["type"])
            )
            await asyncio.wait_for(received.wait(), timeout=10)
            audio = await asyncio.wait_for(tracks["audio"].recv(), timeout=10)
            video = await asyncio.wait_for(tracks["video"].recv(), timeout=10)
            assert isinstance(audio, AudioFrame)
            assert isinstance(video, VideoFrame)

            event = await client.post(
                f"/api/v1/sessions/{session_id}/events",
                headers=headers,
                json={
                    "event": "TEXT_INPUT",
                    "client_event_id": f"text-{uuid.uuid4()}",
                    "text": "你好",
                },
            )
            assert event.status_code == 202, event.text

            event_names: list[str] = []
            completed = False
            async with client.stream(
                "GET",
                f"/api/v1/sessions/{session_id}/events",
                headers={**headers, "Last-Event-ID": "0"},
            ) as stream:
                assert stream.status_code == 200
                async for line in stream.aiter_lines():
                    if line.startswith("event: "):
                        event_names.append(line.removeprefix("event: "))
                    if '"status": "COMPLETED"' in line:
                        completed = True
                        break
            assert completed
            assert "session.state" in event_names
            assert event_names.count("turn.state") >= 4

            action_id = f"wave-{uuid.uuid4()}"
            action = await client.post(
                f"/api/v1/sessions/{session_id}/events",
                headers=headers,
                json={
                    "event": "AVATAR_ACTION",
                    "client_event_id": f"action-{uuid.uuid4()}",
                    "action": {
                        "action_id": action_id,
                        "channel": "gesture",
                        "name": "wave",
                        "intensity": 0.8,
                        "duration_ms": 300,
                        "interrupt_policy": "replace",
                    },
                },
            )
            assert action.status_code == 202, action.text
            action_completed = False
            async with client.stream(
                "GET",
                f"/api/v1/sessions/{session_id}/events",
                headers={**headers, "Last-Event-ID": "0"},
            ) as stream:
                async for line in stream.aiter_lines():
                    if line == "event: action.completed":
                        action_completed = True
                        break
            assert action_completed

            queried = await client.get(f"/api/v1/sessions/{session_id}", headers=headers)
            assert queried.status_code == 200
            assert queried.json()["status"] == "ACTIVE"
        finally:
            await peer.close()
            if session_id is not None:
                closed = await client.delete(f"/api/v1/sessions/{session_id}", headers=headers)
                assert closed.status_code in {202, 204}, closed.text
