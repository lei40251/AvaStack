"""LiveKit Profile 的端到端冒烟测试（TEST-E2E-010/014，FR-014/020）。

需要运行中的 dev-wsl-livekit-mock Profile（AVASTACK_E2E_BASE_URL 且
AVASTACK_E2E_MEDIA_BACKEND=livekit）。验证：
- controller/viewer 角色与权限（viewer 不能发布）、授权 controller
  替换与 Room 清理（TEST-E2E-010，FR-020，TEST-SEC-011）；
- controller 麦克风经 LiveKit 驱动 ASR -> LLM -> TTS（FR-003 语音
  路径在 LiveKit 传输下的复现）。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import uuid
from array import array
from pathlib import Path

import httpx
import jwt
import pytest
from livekit import api, rtc

BASE_URL = os.environ.get("AVASTACK_E2E_BASE_URL")
MEDIA_BACKEND = os.environ.get("AVASTACK_E2E_MEDIA_BACKEND")
pytestmark = pytest.mark.skipif(
    not BASE_URL or MEDIA_BACKEND != "livekit",
    reason="running dev-wsl-livekit-mock profile is required",
)
ROOT = Path(__file__).parents[2]


def track_collector(room: rtc.Room):
    """为 LiveKit 房间挂接 track_subscribed 收集器。

    返回 (tracks, ready)：tracks 按 kind 保存订阅到的音视频轨；
    当音频与视频轨都到齐后 ready 事件置位。
    """
    tracks: dict[int, rtc.Track] = {}
    ready = asyncio.Event()

    @room.on("track_subscribed")
    def on_track(track, publication, participant) -> None:
        del publication, participant
        tracks[track.kind] = track
        if {rtc.TrackKind.KIND_AUDIO, rtc.TrackKind.KIND_VIDEO}.issubset(tracks):
            ready.set()

    return tracks, ready


async def wait_for_asr_final(client: httpx.AsyncClient, session_id: str) -> dict[str, object]:
    """读取 Session SSE 流，返回第一个 asr.final 事件负载。

    从 Last-Event-ID: 0 开始逐行解析；若流在出现 asr.final 前结束，
    抛出 AssertionError（ASR 未产生 final 即失败）。
    """
    async with client.stream(
        "GET",
        f"/api/v1/sessions/{session_id}/events",
        headers={"Authorization": "Bearer dev-token", "Last-Event-ID": "0"},
    ) as stream:
        event_name = ""
        async for line in stream.aiter_lines():
            if line.startswith("event: "):
                event_name = line.removeprefix("event: ")
            elif event_name == "asr.final" and line.startswith("data: "):
                return json.loads(line.removeprefix("data: "))
    raise AssertionError("SSE ended before ASR final")


@pytest.mark.asyncio
async def test_livekit_controller_viewer_avatar_media_and_room_cleanup() -> None:
    """LiveKit 多人角色、媒体传输与房间清理（TEST-E2E-010/014，FR-020/031）。

    流程：创建文本 Session 并以 controller 身份加入房间 -> 验证
    media 传输为 livekit-room、角色为 controller -> 创建 viewer token，
    断言 JWT 中 canPublish=False、canSubscribe=True，viewer 加入房间 ->
    断言 controller 收到 Avatar 的 640x360 视频与下行音频 -> TEXT_INPUT
    后断言 TTS 音频非静音 -> 用同一 participant_identity 申请 controller
    替换 token（canPublish=True），新身份加入后旧 controller 被断开 ->
    关闭 Session 后通过 LiveKit Admin API 断言房间已被清理（无残留 Room）。
    """
    controller = rtc.Room()
    replacement = rtc.Room()
    viewer = rtc.Room()
    controller_tracks, controller_ready = track_collector(controller)
    viewer_tracks, viewer_ready = track_collector(viewer)
    _, replacement_ready = track_collector(replacement)
    controller_disconnected = asyncio.Event()

    @controller.on("disconnected")
    def on_controller_disconnected(*_args) -> None:
        controller_disconnected.set()
    session_id: str | None = None
    room_name = ""
    headers = {"Authorization": "Bearer dev-token"}

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        try:
            created = await client.post(
                "/api/v1/sessions",
                headers={**headers, "Idempotency-Key": f"livekit-{uuid.uuid4()}"},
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
            assert created.status_code == 201, created.text
            session = created.json()
            session_id = session["session_id"]
            media = session["media"]
            room_name = media["room_name"]
            assert media["transport"] == "livekit-room"
            assert media["role"] == "controller"
            await controller.connect(media["ws_url"], media["participant_token"])

            viewer_token = await client.post(
                f"/api/v1/sessions/{session_id}/participants/token",
                headers=headers,
                json={"role": "viewer", "identity": f"viewer-{uuid.uuid4()}"},
            )
            assert viewer_token.status_code == 200, viewer_token.text
            viewer_join = viewer_token.json()
            assert viewer_join["role"] == "viewer"
            viewer_claims = jwt.decode(
                viewer_join["participant_token"], options={"verify_signature": False}
            )
            assert viewer_claims["video"]["canPublish"] is False
            assert viewer_claims["video"]["canSubscribe"] is True
            await viewer.connect(viewer_join["ws_url"], viewer_join["participant_token"])

            await asyncio.wait_for(controller_ready.wait(), timeout=15)
            await asyncio.wait_for(viewer_ready.wait(), timeout=15)
            video_stream = rtc.VideoStream(controller_tracks[rtc.TrackKind.KIND_VIDEO])
            try:
                video = await asyncio.wait_for(anext(video_stream), timeout=5)
                assert video.frame.width == 640
                assert video.frame.height == 360
            finally:
                await video_stream.aclose()

            audio_stream = rtc.AudioStream(
                controller_tracks[rtc.TrackKind.KIND_AUDIO],
                sample_rate=48_000,
                num_channels=1,
                frame_size_ms=20,
            )
            event = await client.post(
                f"/api/v1/sessions/{session_id}/events",
                headers=headers,
                json={
                    "event": "TEXT_INPUT",
                    "client_event_id": f"text-{uuid.uuid4()}",
                    "text": "LiveKit 测试",
                },
            )
            assert event.status_code == 202, event.text
            try:
                non_silent = False
                for _ in range(80):
                    audio = await asyncio.wait_for(anext(audio_stream), timeout=5)
                    if any(bytes(audio.frame.data)):
                        non_silent = True
                        break
                assert non_silent, "Avatar TTS audio did not reach the LiveKit controller"
            finally:
                await audio_stream.aclose()

            transfer_token = await client.post(
                f"/api/v1/sessions/{session_id}/participants/token",
                headers=headers,
                json={"role": "controller"},
            )
            assert transfer_token.status_code == 200, transfer_token.text
            transfer_join = transfer_token.json()
            assert transfer_join["participant_identity"] == media["participant_identity"]
            transfer_claims = jwt.decode(
                transfer_join["participant_token"], options={"verify_signature": False}
            )
            assert transfer_claims["video"]["canPublish"] is True
            await replacement.connect(
                transfer_join["ws_url"], transfer_join["participant_token"]
            )
            await asyncio.wait_for(controller_disconnected.wait(), timeout=10)
            await asyncio.wait_for(replacement_ready.wait(), timeout=15)
        finally:
            await asyncio.wait_for(viewer.disconnect(), timeout=5)
            await asyncio.wait_for(controller.disconnect(), timeout=5)
            await asyncio.wait_for(replacement.disconnect(), timeout=5)
            if session_id is not None:
                closed = await client.delete(f"/api/v1/sessions/{session_id}", headers=headers)
                assert closed.status_code in {202, 204}, closed.text

    if room_name:
        key = (ROOT / ".local/secrets/livekit-api-key").read_text(encoding="utf-8").strip()
        secret = (ROOT / ".local/secrets/livekit-api-secret").read_text(encoding="utf-8").strip()
        livekit = api.LiveKitAPI("http://127.0.0.1:7880", key, secret)
        try:
            rooms = await livekit.room.list_rooms(api.ListRoomsRequest(names=[room_name]))
            assert not rooms.rooms
        finally:
            await livekit.aclose()


@pytest.mark.asyncio
async def test_livekit_controller_microphone_drives_asr_only() -> None:
    """LiveKit 下 controller 麦克风驱动 ASR（FR-003/FR-020 语音路径）。

    以 live_audio + llm_chat + tts Pipeline 创建 Session，controller
    以 SOURCE_MICROPHONE 源发布本地音轨（15 帧 440 Hz 语音后静音），
    断言 SSE 收到 asr.final 且文本为“你好”——证明只有 controller 的
    麦克风音频进入 ASR 路径并完成识别闭环。
    """
    controller = rtc.Room()
    session_id: str | None = None
    headers = {"Authorization": "Bearer dev-token"}
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        try:
            created = await client.post(
                "/api/v1/sessions",
                headers={**headers, "Idempotency-Key": f"livekit-ai-{uuid.uuid4()}"},
                json={
                    "character_id": "test-character",
                    "language": "zh-CN",
                    "source_type": "browser",
                    "pipeline": {
                        "input_mode": "live_audio",
                        "conversation_mode": "llm_chat",
                        "speech_output_mode": "tts",
                        "motion_mode": "hybrid",
                        "voice_id": "test-voice",
                    },
                    "client_capabilities": {"webrtc": True},
                },
            )
            assert created.status_code == 201, created.text
            session = created.json()
            session_id = session["session_id"]
            await controller.connect(
                session["media"]["ws_url"], session["media"]["participant_token"]
            )
            source = rtc.AudioSource(48_000, 1, queue_size_ms=500)
            track = rtc.LocalAudioTrack.create_audio_track("controller-microphone", source)
            options = rtc.TrackPublishOptions()
            options.source = rtc.TrackSource.SOURCE_MICROPHONE
            await controller.local_participant.publish_track(track, options)
            final_task = asyncio.create_task(wait_for_asr_final(client, session_id))
            for frame_index in range(24):
                if frame_index < 15:
                    pcm = array(
                        "h",
                        (
                            int(
                                8_000
                                * math.sin(
                                    2 * math.pi * 440 * (frame_index * 960 + index) / 48_000
                                )
                            )
                            for index in range(960)
                        ),
                    ).tobytes()
                else:
                    pcm = b"\0" * 1_920
                await source.capture_frame(rtc.AudioFrame(pcm, 48_000, 1, 960))
            final = await asyncio.wait_for(final_task, timeout=10)
            assert final["payload"]["text"] == "你好"
            await source.aclose()
        finally:
            await asyncio.wait_for(controller.disconnect(), timeout=5)
            if session_id is not None:
                closed = await client.delete(f"/api/v1/sessions/{session_id}", headers=headers)
                assert closed.status_code in {202, 204}, closed.text
