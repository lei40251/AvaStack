from __future__ import annotations

import asyncio

import pytest
from aiortc import RTCPeerConnection, RTCSessionDescription
from av import AudioFrame, VideoFrame
from xavatar_avatar.media import AiortcMediaAdapter
from xavatar_avatar.media import TestAudioTrack as AvatarTestAudioTrack


@pytest.mark.asyncio
async def test_aiortc_adapter_establishes_media_and_delivers_audio_video() -> None:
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
    assert local is not None

    try:
        answer_type, answer_sdp = await adapter.negotiate(
            "session-media", sdp_type=local.type, sdp=local.sdp
        )
        await client.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type=answer_type))
        await asyncio.wait_for(received.wait(), timeout=10)
        audio = await asyncio.wait_for(tracks["audio"].recv(), timeout=10)
        video = await asyncio.wait_for(tracks["video"].recv(), timeout=10)
        assert isinstance(audio, AudioFrame)
        assert audio.sample_rate == 48_000
        assert isinstance(video, VideoFrame)
        assert (video.width, video.height) == (640, 360)
    finally:
        await client.close()
        await adapter.close_all()
