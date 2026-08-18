"""live_audio 直驱 Pipeline 的端到端测试（TEST-E2E-015/016，FR-032/033）。

需要运行中的 dev-mock Profile。用 aiortc 客户端推入本地 440 Hz 音调，
分别验证两种 LIVE_AUDIO 直驱组合：
- BYPASS + PASSTHROUGH：浏览器原声直驱（TEST-E2E-015）——下行音频非静音；
- BYPASS + VOICE_CONVERSION：浏览器变声驱动（TEST-E2E-016，FR-033）——
  下行音频非静音（确定性变声输出）。
"""
from __future__ import annotations

import asyncio
import math
import os
import uuid
from array import array
from fractions import Fraction

import httpx
import pytest
from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame

BASE_URL = os.environ.get("AVASTACK_E2E_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="running dev-mock profile is required")


class ToneInputTrack(AudioStreamTrack):
    """生成 48 kHz 单声道 440 Hz 正弦波音调的本地音频轨。

    每 20 ms（960 采样）产出一帧，模拟浏览器麦克风上行音频，
    供 Avatar 原声直驱 / 变声路径消费。
    """
    def __init__(self) -> None:
        super().__init__()
        self._pts = 0

    async def recv(self) -> AudioFrame:
        """产出下一帧 20 ms 440 Hz 正弦波 PCM（48 kHz 单声道）。"""
        await asyncio.sleep(0.02)
        samples = array(
            "h",
            (
                int(8_000 * math.sin(2 * math.pi * 440 * (self._pts + index) / 48_000))
                for index in range(960)
            ),
        )
        frame = AudioFrame(format="s16", layout="mono", samples=960)
        frame.sample_rate = 48_000
        frame.pts = self._pts
        frame.time_base = Fraction(1, 48_000)
        frame.planes[0].update(samples.tobytes())
        self._pts += 960
        return frame


@pytest.mark.parametrize(
    "pipeline",
    [
        {
            "input_mode": "live_audio",
            "conversation_mode": "bypass",
            "speech_output_mode": "passthrough",
            "motion_mode": "audio_reactive",
        },
        {
            "input_mode": "live_audio",
            "conversation_mode": "bypass",
            "speech_output_mode": "voice_conversion",
            "motion_mode": "audio_reactive",
            "voice_conversion_profile_id": "test",
        },
    ],
)
@pytest.mark.asyncio
async def test_running_live_audio_pipeline_returns_non_silent_audio(
    pipeline: dict[str, str],
) -> None:
    """live_audio 直驱 Pipeline 必须回传非静音下行音频（TEST-E2E-015/016）。

    参数化两种 Pipeline：PASSTHROUGH 原声直驱与 VOICE_CONVERSION 变声。
    流程：创建 Session -> WebRTC 协商 -> 上行推入音调 -> 订阅 Avatar
    下行音频轨，在 80 帧（约 1.6 秒）内必须收到非静音 PCM——
    证明下行音频确实来自浏览器原声/变声输出，而非静音占位。
    """
    peer = RTCPeerConnection()
    remote_audio: asyncio.Future = asyncio.get_running_loop().create_future()
    session_id: str | None = None

    @peer.on("track")
    def on_track(track) -> None:
        if track.kind == "audio" and not remote_audio.done():
            remote_audio.set_result(track)

    headers = {"Authorization": "Bearer dev-token"}
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        try:
            created = await client.post(
                "/api/v1/sessions",
                headers={**headers, "Idempotency-Key": f"audio-{uuid.uuid4()}"},
                json={
                    "character_id": "test-character",
                    "source_type": "browser",
                    "pipeline": pipeline,
                    "client_capabilities": {"webrtc": True},
                },
            )
            assert created.status_code == 201, created.text
            session_id = created.json()["session_id"]
            peer.addTrack(ToneInputTrack())
            peer.addTransceiver("video", direction="recvonly")
            offer = await peer.createOffer()
            await peer.setLocalDescription(offer)
            local = peer.localDescription
            assert local is not None
            answer = await client.post(
                f"/api/v1/sessions/{session_id}/webrtc/offer",
                headers=headers,
                json={"type": "offer", "sdp": local.sdp},
            )
            assert answer.status_code == 200, answer.text
            await peer.setRemoteDescription(
                RTCSessionDescription(type=answer.json()["type"], sdp=answer.json()["sdp"])
            )
            track = await asyncio.wait_for(remote_audio, timeout=10)
            non_silent = False
            for _ in range(80):
                frame = await asyncio.wait_for(track.recv(), timeout=3)
                raw = bytes(frame.planes[0])
                if any(raw):
                    non_silent = True
                    break
            assert non_silent, f"{pipeline['speech_output_mode']} returned only silence"
        finally:
            await peer.close()
            if session_id is not None:
                closed = await client.delete(f"/api/v1/sessions/{session_id}", headers=headers)
                assert closed.status_code in {202, 204}, closed.text
