"""doctor-media 媒体链路自检工具（make doctor-media 的入口）。

在无 GPU 的开发环境下，用 aiortc 的确定性测试音/视频轨做一次端到端媒体
协商与收发探针：
- 本地起一个 RTCPeerConnection，发送测试音频轨并声明只接收视频；
- 与 Avatar 的 AiortcMediaAdapter 完成 SDP 协商（ICE/DTLS/SRTP 闭环）；
- 验证能收到 48 kHz 音频帧与 640x360 视频帧（确定性 M1 假件约定）。

通过则打印 MEDIA READY，否则抛出异常并以非零码退出
（FR-013：“本地、无 GPU、确定性”开发环境验证的一环）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# 工具脚本直接从源码路径引用，不依赖安装：
ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "libs/python"))
sys.path.insert(0, str(ROOT / "services/avatar_worker/src"))

from aiortc import RTCPeerConnection, RTCSessionDescription  # noqa: E402
from av import AudioFrame, VideoFrame  # noqa: E402
from avastack_avatar.media import (  # noqa: E402
    AiortcMediaAdapter,
)
from avastack_avatar.media import TestAudioTrack as AvatarTestAudioTrack  # noqa: E402


async def probe() -> None:
    """执行一次媒体协商与音视频收包探针（见模块 docstring）。"""
    adapter = AiortcMediaAdapter()
    client = RTCPeerConnection()
    tracks: dict[str, object] = {}
    # 收到音/视频轨后置位事件，供后续超时等待使用。
    received = asyncio.Event()

    @client.on("track")
    def on_track(track) -> None:
        tracks[track.kind] = track
        # 音频与视频都到达后，通知主流程继续。
        if {"audio", "video"}.issubset(tracks):
            received.set()

    client.addTrack(AvatarTestAudioTrack())
    # 视频方向为 recvonly：由服务端（Adapter）发送、本地接收。
    client.addTransceiver("video", direction="recvonly")
    offer = await client.createOffer()
    await client.setLocalDescription(offer)
    local = client.localDescription
    if local is None:
        raise RuntimeError("client did not produce an SDP offer")
    try:
        # 与 Adapter 完成应答协商（aiortc 直连，不经过信令服务器）。
        answer_type, answer_sdp = await adapter.negotiate(
            "doctor-media", sdp_type=local.type, sdp=local.sdp
        )
        await client.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type=answer_type))
        # 10 秒内必须收到双轨；再各取一帧校验格式与参数。
        await asyncio.wait_for(received.wait(), timeout=10)
        audio = await asyncio.wait_for(tracks["audio"].recv(), timeout=10)
        video = await asyncio.wait_for(tracks["video"].recv(), timeout=10)
        # 确定性 M1 假件约定：音频 48 kHz、视频 640x360。
        if not isinstance(audio, AudioFrame) or audio.sample_rate != 48_000:
            raise RuntimeError("audio probe returned an unexpected frame")
        if not isinstance(video, VideoFrame) or (video.width, video.height) != (640, 360):
            raise RuntimeError("video probe returned an unexpected frame")
    finally:
        # 无论成败都关闭连接与 Adapter，避免遗留占用。
        await client.close()
        await adapter.close_all()
    print("MEDIA READY: aiortc ICE/DTLS/SRTP and deterministic audio/video frames passed")


if __name__ == "__main__":
    asyncio.run(probe())
