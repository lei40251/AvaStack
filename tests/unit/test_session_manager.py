"""共享容量、会话隔离与音视频协商。无需外部模型或 SIP 服务器。"""
import asyncio
import os
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from studio.api.app import create_app
from studio.config import Settings
from studio.providers.asr_client import ASRClient
from studio.providers.llm_client import LLMClient
from studio.providers.renderer_client import RendererClient
from studio.providers.tts_client import TTSClient
from studio.session.session_manager import SessionLimitReached, SessionManager


class SessionManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://unused", "STUDIO_DATA_DIR": temp.name,
                                     "STUDIO_MAX_SESSIONS": "2", "TURN_URL": "", "STUDIO_ICE_RELAY_ONLY": "0"}):
            self.settings = Settings.load()
        async def idle_recognize(client, audio, session_id, on_segment):
            while await audio.get() is not None:
                pass

        asr = patch.object(ASRClient, "stream_recognize", idle_recognize)
        asr.start()
        self.addCleanup(asr.stop)
        self.manager = SessionManager(self.settings.max_sessions)
        self.addAsyncCleanup(self.manager.close_all)

    def create(self, **options):
        connection = SimpleNamespace(connected=True, close=AsyncMock(), trace_fields=dict,
                                     rtp_snapshot=AsyncMock(return_value=[]))
        return self.manager.create(lambda: connection, None, self.settings, **options)

    async def test_demo_assets(self):
        async with TestClient(TestServer(create_app(self.settings))) as client:
            page = await (await client.get("/")).text()
            for path, mime in (("/static/studio.css", "text/css"), ("/static/client.js", "javascript")):
                self.assertIn(f'"{path}"', page)
                response = await client.get(path)
                self.assertEqual(response.status, 200)
                self.assertIn(mime, response.content_type)
                self.assertTrue(await response.read())
            for path in ("/config.py", "/static/config.py", "/studio.css", "/client.js"):
                self.assertEqual((await client.get(path)).status, 404)

    async def test_limit_isolation_reuse_and_shutdown(self):
        first = self.create(video=False)
        second = self.create()
        self.assertNotEqual(first.id, second.id)
        self.assertIsNot(first.audio_input.resampler, second.audio_input.resampler)
        first.audio_input.asr_audio_queue.put_nowait(b"first")
        self.assertTrue(second.audio_input.asr_audio_queue.empty())
        self.assertIsNot(first.echo, second.echo)
        factory = Mock()
        with self.assertRaises(SessionLimitReached):
            self.manager.create(factory, None, self.settings)
        factory.assert_not_called()
        await asyncio.gather(self.manager.close(first.id), self.manager.close(first.id))
        first.connection.close.assert_awaited_once()
        self.assertIsNone(self.manager.get(first.id))
        self.assertIs(self.manager.get(second.id), second)
        second.connection.close.assert_not_awaited()
        third = self.create()
        await self.manager.close_all()
        for call in (second, third):
            call.connection.close.assert_awaited_once()
            self.assertIsNone(self.manager.get(call.id))

    async def test_lease_and_cancelled_waiter_do_not_interrupt_release(self):
        self.manager = SessionManager(1)
        self.addAsyncCleanup(self.manager.close_all)
        started, resume = asyncio.Event(), asyncio.Event()

        async def slow_close():
            started.set()
            await resume.wait()

        call = self.create(lease_seconds=0)
        call.connection.close.side_effect = slow_close
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.assertIn(call.id, self.manager)
            self.assertIsNone(self.manager.get(call.id))
            waiter = asyncio.create_task(self.manager.close(call.id))
            await asyncio.sleep(0)
            waiter.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiter
            with self.assertRaises(SessionLimitReached):
                self.create()
        finally:
            resume.set()
        await self.manager.close(call.id)
        call.connection.close.assert_awaited_once()
        self.assertNotIn(call.id, self.manager)
        self.assertFalse(self.create().closed)

    async def test_invalid_capacity(self):
        with patch.dict(os.environ, {"STUDIO_MAX_SESSIONS": "0"}):
            with self.assertRaisesRegex(ValueError, "STUDIO_MAX_SESSIONS"):
                Settings.load()

    async def test_negotiation_failure_releases_capacity(self):
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(pc.close)
        pc.addTrack(AudioStreamTrack())
        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        offer = {"type": "offer", "sdp": pc.localDescription.sdp}
        async with TestClient(TestServer(create_app(replace(self.settings, max_sessions=1)))) as client:
            # 远端描述和采集任务已安装，模拟应答阶段失败。
            with patch.object(RTCPeerConnection, "createAnswer", side_effect=web.HTTPBadRequest()):
                self.assertEqual((await client.post("/api/rtc", json=offer)).status, 400)
            response = await client.post("/api/rtc", json=offer)
            self.assertEqual(response.status, 200, await response.text())
            answer = await response.json()
            await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
            async with asyncio.timeout(5):
                await pc.getReceivers()[0].track.recv()
                await pc.close()
                url = "/api/sessions/" + answer["session"] + "/trace"
                while (await client.get(url)).status != 404:
                    await asyncio.sleep(0.02)

    async def test_video_required_and_conversation_reply(self):
        settings = replace(self.settings, max_sessions=1, render_url="", direct_render_url="ws://unused/stream",
                           demo_mode_picker=False, tts_sentence_streaming=False, render_reply_streaming=False)
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(pc.close)
        pc.addTrack(AudioStreamTrack())
        await pc.setLocalDescription(await pc.createOffer())
        offer = {"type": "offer", "sdp": pc.localDescription.sdp}

        async def recognize(self, audio, session_id, on_segment):
            if await audio.get() is not None:
                on_segment({"index": 0, "slice_type": 2, "text": "你好"})
                while await audio.get() is not None:
                    pass

        async def synthesize(self, text, trace, on_pcm):
            pcm = (b"\x00\x08" * 25 + b"\x00\xf8" * 25) * 120
            on_pcm(pcm)
            return pcm

        async with TestClient(TestServer(create_app(settings))) as client:
            self.assertEqual((await client.post("/api/rtc", json=dict(offer, auto=False))).status, 400)
            for mode in ("conversation", "direct"):
                response = await client.post("/api/rtc", json=dict(offer, mode=mode))
                self.assertEqual(response.status, 400)
                self.assertIn("视频", await response.text())
            video = pc.addTransceiver("video", direction="sendonly")
            for direction in ("sendonly", "inactive"):
                video.direction = direction
                invalid = await pc.createOffer()
                response = await client.post("/api/rtc", json=dict(offer, sdp=invalid.sdp))
                self.assertEqual(response.status, 400)
                self.assertIn("视频", await response.text())
            video.direction = "sendrecv"
            await pc.setLocalDescription(await pc.createOffer())
            offer["sdp"] = pc.localDescription.sdp
            with patch.object(RendererClient, "render") as render, patch.object(RendererClient, "idle_video") as idle, \
                    patch.object(ASRClient, "stream_recognize", recognize), patch.object(LLMClient, "reply", return_value="你好"), \
                    patch.object(TTSClient, "synthesize", synthesize):
                response = await client.post("/api/rtc", json=offer)
                self.assertEqual(response.status, 200, await response.text())
                answer = await response.json()
                self.assertIn("a=sendonly", answer["sdp"].split("m=video", 1)[1])
                await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
                base = "/api/sessions/" + answer["session"]
                self.assertEqual((await client.post("/api/rtc", json=offer)).status, 503)
                async with asyncio.timeout(8):
                    track = pc.getReceivers()[0].track
                    await track.recv()
                    self.assertEqual((await client.post(base + "/start")).status, 404)
                    self.assertEqual((await client.post(base + "/stop")).status, 404)
                    while not any(abs(s) > 100 for s in memoryview((await track.recv()).planes[0]).cast("h")):
                        pass
                    while True:
                        trace = await (await client.get(base + "/trace")).json()
                        if not trace["busy"]:
                            break
                        await asyncio.sleep(0.02)
                self.assertEqual(trace["status"], "complete", trace)
                self.assertTrue(Path(settings.data_dir, answer["session"], trace["saved_turn"] + ".json").exists())
                render.assert_awaited_once()
                idle.assert_not_called()
            self.assertEqual((await client.delete(base)).status, 200)
            self.assertEqual((await client.get(base + "/trace")).status, 404)
