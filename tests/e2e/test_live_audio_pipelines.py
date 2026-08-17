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

BASE_URL = os.environ.get("XAVATAR_E2E_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="running dev-mock profile is required")


class ToneInputTrack(AudioStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self._pts = 0

    async def recv(self) -> AudioFrame:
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
