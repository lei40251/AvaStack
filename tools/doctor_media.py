from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "libs/python"))
sys.path.insert(0, str(ROOT / "services/avatar_worker/src"))

from aiortc import RTCPeerConnection, RTCSessionDescription  # noqa: E402
from av import AudioFrame, VideoFrame  # noqa: E402
from xavatar_avatar.media import (  # noqa: E402
    AiortcMediaAdapter,
)
from xavatar_avatar.media import TestAudioTrack as AvatarTestAudioTrack  # noqa: E402


async def probe() -> None:
    adapter = AiortcMediaAdapter()
    client = RTCPeerConnection()
    tracks: dict[str, object] = {}
    received = asyncio.Event()

    @client.on("track")
    def on_track(track) -> None:
        tracks[track.kind] = track
        if {"audio", "video"}.issubset(tracks):
            received.set()

    client.addTrack(AvatarTestAudioTrack())
    client.addTransceiver("video", direction="recvonly")
    offer = await client.createOffer()
    await client.setLocalDescription(offer)
    local = client.localDescription
    if local is None:
        raise RuntimeError("client did not produce an SDP offer")
    try:
        answer_type, answer_sdp = await adapter.negotiate(
            "doctor-media", sdp_type=local.type, sdp=local.sdp
        )
        await client.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type=answer_type))
        await asyncio.wait_for(received.wait(), timeout=10)
        audio = await asyncio.wait_for(tracks["audio"].recv(), timeout=10)
        video = await asyncio.wait_for(tracks["video"].recv(), timeout=10)
        if not isinstance(audio, AudioFrame) or audio.sample_rate != 48_000:
            raise RuntimeError("audio probe returned an unexpected frame")
        if not isinstance(video, VideoFrame) or (video.width, video.height) != (640, 360):
            raise RuntimeError("video probe returned an unexpected frame")
    finally:
        await client.close()
        await adapter.close_all()
    print("MEDIA READY: aiortc ICE/DTLS/SRTP and deterministic audio/video frames passed")


if __name__ == "__main__":
    asyncio.run(probe())
