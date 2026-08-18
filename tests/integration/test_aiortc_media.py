"""aiortc 媒体适配器的进程内集成测试（TEST-CT-009/014，FR-014/023）。

不依赖外部进程，直接在内存中运行 AiortcMediaAdapter 与 aiortc 对端
完成 WebRTC 协商，验证统一 MediaAdapter 契约（FR-014：业务代码只
依赖统一接口，按 Profile 装配实现）与媒体输出格式：音频 48 kHz、
视频 640x360（TEST-E2E-006 的 aiortc 直连语义在适配器层的最小复现）。
"""
from __future__ import annotations

import asyncio

import pytest
from aiortc import RTCPeerConnection, RTCSessionDescription
from av import AudioFrame, VideoFrame
from avastack_avatar.media import AiortcMediaAdapter
from avastack_avatar.media import TestAudioTrack as AvatarTestAudioTrack


@pytest.mark.asyncio
async def test_aiortc_adapter_establishes_media_and_delivers_audio_video() -> None:
    """AiortcMediaAdapter 必须完成协商并回传音视频轨（TEST-CT-009/014）。

    流程：本地 aiortc 对端推入 TestAudioTrack 音频并请求接收视频 ->
    adapter.negotiate 返回 SDP answer -> 对端应收到音频轨（48 kHz
    单声道 AudioFrame）与视频轨（640x360 VideoFrame）-> 关闭并释放
    全部资源（adapter.close_all）。
    """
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
