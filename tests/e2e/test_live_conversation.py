"""LIVE_AUDIO + LLM_CHAT + TTS 语音对话闭环的端到端测试（TEST-E2E-002/003）。

需要运行中的 dev-mock Profile。验证 FR-003 的完整流水线
（ASR final -> LLM token -> 分句 -> TTS PCM -> Avatar 下行音频）与
FR-008 的用户打断语义（generation 只增加一次、300 ms 内确认、
旧 generation 音频被冲刷）。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import time
import uuid
from array import array
from fractions import Fraction

import httpx
import pytest
from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame

BASE_URL = os.environ.get("AVASTACK_E2E_BASE_URL")
pytestmark = pytest.mark.skipif(not BASE_URL, reason="running dev-mock profile is required")


class UtteranceTrack(AudioStreamTrack):
    """模拟“说一句话后停顿”的上行语音轨。

    前 speech_frames 帧（默认 15 帧约 300 ms）为 440 Hz 语音，
    之后为静音，用于触发 ASR final 与端点检测。
    """
    def __init__(self, speech_frames: int = 15) -> None:
        super().__init__()
        self._pts = 0
        self._speech_frames = speech_frames

    async def recv(self) -> AudioFrame:
        """产出下一帧：语音阶段输出 440 Hz 正弦波，之后输出静音（48 kHz 单声道）。"""
        await asyncio.sleep(0.02)
        frame_index = self._pts // 960
        if frame_index < self._speech_frames:
            samples = array(
                "h",
                (
                    int(8_000 * math.sin(2 * math.pi * 440 * (self._pts + index) / 48_000))
                    for index in range(960)
                ),
            ).tobytes()
        else:
            samples = b"\0" * 1_920
        frame = AudioFrame(format="s16", layout="mono", samples=960)
        frame.sample_rate = 48_000
        frame.pts = self._pts
        frame.time_base = Fraction(1, 48_000)
        frame.planes[0].update(samples)
        self._pts += 960
        return frame


async def read_sse(client: httpx.AsyncClient, session_id: str, queue: asyncio.Queue) -> None:
    """持续读取 Session 的 SSE 事件流，把 (事件名, 事件负载) 写入队列。

    从 Last-Event-ID: 0 开始，逐行解析 event: / data: 帧并放入
    asyncio.Queue，供 wait_event 按名消费；任务由调用方负责取消。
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
            elif line.startswith("data: "):
                await queue.put((event_name, json.loads(line.removeprefix("data: "))))


async def wait_event(queue: asyncio.Queue, name: str, *, status: str | None = None):
    """从事件队列中等待指定名称（可带 status 过滤）的下一个事件并返回其负载。

    跳过名称不匹配或状态不匹配的事件；10 秒内未等到即超时失败。
    """
    while True:
        event_name, payload = await asyncio.wait_for(queue.get(), timeout=10)
        if event_name != name:
            continue
        if status is not None and payload["payload"].get("status") != status:
            continue
        return payload


@pytest.mark.asyncio
async def test_live_audio_asr_llm_tts_and_interrupt_flush() -> None:
    """语音闭环与打断冲刷（TEST-E2E-002/003，FR-003/FR-008）。

    流程：创建 LIVE_AUDIO + LLM_CHAT + TTS + HYBRID Session -> WebRTC
    协商 -> 上行“你好”语音 -> 断言 SSE 收到 asr.final（文本为“你好”）
    与 turn.state=SPEAKING -> 断言 Avatar 下行音频非静音（TTS 回复
    到达 WebRTC）-> 提交 INTERRUPT -> 断言 300 ms 内收到 interrupt.ack、
    force_flushed=True、generation=2 -> 断言随后 0.3 秒内连续 5 帧
    静音（旧 generation TTS 被冲刷，迟到数据不播放）。
    """
    peer = RTCPeerConnection()
    remote_audio: asyncio.Future = asyncio.get_running_loop().create_future()
    session_id: str | None = None
    sse_task: asyncio.Task | None = None

    @peer.on("track")
    def on_track(track) -> None:
        if track.kind == "audio" and not remote_audio.done():
            remote_audio.set_result(track)

    headers = {"Authorization": "Bearer dev-token"}
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        try:
            created = await client.post(
                "/api/v1/sessions",
                headers={**headers, "Idempotency-Key": f"live-ai-{uuid.uuid4()}"},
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
            session_id = created.json()["session_id"]
            events: asyncio.Queue = asyncio.Queue()
            sse_task = asyncio.create_task(read_sse(client, session_id, events))

            peer.addTrack(UtteranceTrack())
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

            final = await wait_event(events, "asr.final")
            assert final["payload"]["text"] == "你好"
            await wait_event(events, "turn.state", status="SPEAKING")

            heard_reply = False
            for _ in range(100):
                frame = await asyncio.wait_for(track.recv(), timeout=2)
                if any(bytes(frame.planes[0])):
                    heard_reply = True
                    break
            if not heard_reply:
                buffered_events = []
                while not events.empty():
                    buffered_events.append(events.get_nowait())
                pytest.fail(f"TTS reply never reached WebRTC; events={buffered_events!r}")

            started = time.monotonic()
            interrupted = await client.post(
                f"/api/v1/sessions/{session_id}/events",
                headers=headers,
                json={
                    "event": "INTERRUPT",
                    "client_event_id": f"interrupt-{uuid.uuid4()}",
                },
            )
            assert interrupted.status_code == 202, interrupted.text
            ack = await wait_event(events, "interrupt.ack")
            assert time.monotonic() - started < 0.3
            assert ack["payload"]["force_flushed"] is True
            assert ack["generation"] == 2

            consecutive_silent = 0
            silence_started = time.monotonic()
            while consecutive_silent < 5 and time.monotonic() - silence_started < 0.3:
                frame = await asyncio.wait_for(track.recv(), timeout=1)
                if any(bytes(frame.planes[0])):
                    consecutive_silent = 0
                else:
                    consecutive_silent += 1
            assert consecutive_silent == 5, "old-generation TTS remained queued after interrupt"
        finally:
            if sse_task is not None:
                sse_task.cancel()
                await asyncio.gather(sse_task, return_exceptions=True)
            await peer.close()
            if session_id is not None:
                closed = await client.delete(f"/api/v1/sessions/{session_id}", headers=headers)
                assert closed.status_code in {202, 204}, closed.text
