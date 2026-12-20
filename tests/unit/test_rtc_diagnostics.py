# 回归测试：会话抓包、导出白名单及异常收尾
# 各用例说明触发条件和预期行为，媒体用例需相应编解码依赖
"""Run with Studio's pinned dependencies; RTC_CAPTURE_DIR keeps a Wireshark fixture"""

import asyncio
import io
import zipfile
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from aiortc import AudioStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.rtp import RtcpPacket, RtcpPsfbPacket, RtcpRrPacket, RtpPacket

from studio.api.app import create_app
from studio.config import Settings
from studio.providers.asr_client import ASRClient
from studio.rtc.capture import RtcDiagnostics


# 解析 PCAPNG 包记录，提取测试需要的媒体字节
def packets(path):
    data = path.read_bytes()
    offset = 0
    while offset < len(data):
        kind, size = struct.unpack_from("<II", data, offset)
        assert size >= 12 and size % 4 == 0
        assert struct.unpack_from("<I", data, offset + size - 4)[0] == size
        if kind == 6:
            _, high, low, length, original = struct.unpack_from("<IIIII", data, offset + 8)
            assert length == original
            packet = data[offset + 28:offset + 28 + length]
            assert len(packet) == length
            source, target, udp_length, _ = struct.unpack_from("!HHHH", packet, 20)
            assert udp_length == len(packet) - 20
            yield (high << 32) | low, source, target, packet[28:]
        offset += size
    assert offset == len(data)


class RtcDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    # 为异步用例建立临时目录及资源清理钩子
    async def asyncSetUp(self):
        async def recognize(client, audio, session_id, on_segment):
            while await audio.get() is not None:
                pass

        asr = patch.object(ASRClient, "stream_recognize", recognize)
        asr.start()
        self.addCleanup(asr.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(os.getenv("RTC_CAPTURE_DIR", self.temp.name))
        self.directory.mkdir(parents=True, exist_ok=True)

    # 构建应用测试配置，按用例选择是否启用 RTC 诊断
    def settings(self, enabled=False):
        with patch.dict(os.environ, {"LLM_BASE_URL": "http://unused", "TURN_URL": "",
                                     "STUDIO_ICE_RELAY_ONLY": "0",
                                     "STUDIO_RTC_DIAGNOSTICS": "1" if enabled else "0",
                                     "STUDIO_OPUS_FEC": "1" if enabled else "0",
                                     "STUDIO_DATA_DIR": str(self.directory)}):
            return Settings.load()

    # 向真实测试应用协商连接，供抓包及隔离断言使用
    async def connect(self, client):
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(pc.close)
        pc.addTrack(AudioStreamTrack())
        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        response = await client.post("/api/rtc", json={
            "type": "offer", "sdp": pc.localDescription.sdp})
        self.assertEqual(response.status, 200, await response.text())
        answer = await response.json()
        await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], answer["type"]))
        async with asyncio.timeout(10):
            while pc.connectionState != "connected":
                await asyncio.sleep(0.02)
        return pc, answer

    # 验证真实应用的信令和媒体抓包，并检查不同会话文件隔离
    async def test_real_app_capture_and_session_isolation(self):
        async with TestClient(TestServer(create_app(self.settings(True)))) as client:
            # Two concurrent connections exercise instance hooks and BUNDLE deduplication
            first, second = await asyncio.gather(self.connect(client), self.connect(client))
            pc, answer = first
            transport = pc.getTransceivers()[0].sender.transport
            compound = bytes(RtcpRrPacket(ssrc=12345, reports=[])) + bytes(
                RtcpPsfbPacket(fmt=1, ssrc=12345, media_ssrc=67890, fci=b""))
            await transport._send_rtp(compound)
            # Invalid authenticated media exercises the real unprotect failure path
            await transport.transport._send(b"\x80\x6f" + b"\0" * 30)
            await asyncio.sleep(2)
            live = await client.get("/api/sessions/" + answer["session"] + "/capture")
            self.assertTrue((await live.json())["active"])
            blocked = await client.get("/api/sessions/" + answer["session"] + "/capture.zip")
            self.assertEqual(blocked.status, 409)
            for _, reply in (first, second):
                result = await client.delete("/api/sessions/" + reply["session"])
                self.assertEqual(result.status, 200)
                base = "/api/sessions/" + reply["session"]
                async with asyncio.timeout(5):
                    while (await (await client.get(base + "/capture")).json())["pending"]:
                        await asyncio.sleep(0.01)
                response = await client.get(base + "/capture.zip")
                self.assertEqual(response.status, 200)
                self.assertIn("attachment", response.headers["Content-Disposition"])
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                with zipfile.ZipFile(io.BytesIO(await response.read())) as bundle:
                    self.assertEqual(set(bundle.namelist()), {
                        "rtc/media.pcapng", "rtc/offer.sdp", "rtc/answer.sdp",
                        "rtc/signaling.jsonl", "rtc/manifest.json"})
                    self.assertEqual(bundle.read("rtc/media.pcapng"),
                                     (self.directory / reply["session"] / "rtc/media.pcapng").read_bytes())

        # A new application has no in-memory session objects, but saved captures remain downloadable
        async with TestClient(TestServer(create_app(self.settings()))) as restarted:
            for _, reply in (first, second):
                response = await restarted.get("/api/sessions/" + reply["session"] + "/capture.zip")
                self.assertEqual(response.status, 200)
                await response.read()

        for _, reply in (first, second):
            directory = self.directory / reply["session"] / "rtc"
            manifest = json.loads((directory / "manifest.json").read_text())
            self.assertIsNone(manifest["error"])
            self.assertFalse(manifest["truncated"])
            self.assertEqual(manifest["dropped_records"], 0)
            self.assertEqual(len(manifest["transports"]), 1)
            self.assertTrue(manifest["transports"][0]["selected_pairs"])
            self.assertEqual((directory / "answer.sdp").read_bytes().decode(), reply["sdp"])
            self.assertIn("a=candidate:", (directory / "offer.sdp").read_text())
            events = [json.loads(line) for line in (directory / "signaling.jsonl").read_text().splitlines()]
            self.assertTrue(all(event["session"] == reply["session"] for event in events))
            self.assertIn("setRemoteDescription.success", [event["event"] for event in events])
            self.assertIn("setLocalDescription.success", [event["event"] for event in events])
            decoder = next(event for event in events if event["event"] == "audio.decoder.configured")
            self.assertTrue(decoder["fec"])
            self.assertTrue(decoder["opus_fec_available"])
            self.assertIn("audio.decoder.summary", [event["event"] for event in events])
            self.assertIn("useinbandfec=1", reply["sdp"])
            self.assertEqual(events[-1]["event"], "capture.closed")
            decoded = list(packets(directory / "media.pcapng"))
            media = decoded
            self.assertTrue(all(item[1] in (5004, 6004, 5005, 6005) for item in decoded))
            self.assertNotIn("event_udp_port", manifest)
            self.assertTrue(any(item[1] == 5004 for item in media))
            self.assertTrue(any(item[1] == 6004 for item in media))
            self.assertTrue(any(item[1] == 5005 for item in media))
            self.assertTrue(any(item[1] == 6005 for item in media))
            for _, source, _, payload in media:
                if source in (5004, 6004):
                    RtpPacket.parse(payload)
                else:
                    RtcpPacket.parse(payload)
            if reply["session"] == answer["session"]:
                self.assertTrue(any(item[1] == 6005 and item[3] == compound for item in decoded))
                self.assertTrue(any("unprotect failed" in event.get("detail", "") for event in events))
        print("Wireshark fixtures:", self.directory)

    # 验证诊断关闭时不创建抓包产物
    async def test_disabled_creates_no_capture(self):
        settings = self.settings()
        self.assertFalse(settings.rtc_diagnostics)
        before = set(self.directory.glob("*/rtc"))
        async with TestClient(TestServer(create_app(settings))) as client:
            _, answer = await self.connect(client)
            await client.delete("/api/sessions/" + answer["session"])
        self.assertEqual(set(self.directory.glob("*/rtc")), before)

    # 验证诊断 ZIP 只收集白名单文件，缺失会话行为符合接口约定
    async def test_archive_allowlist_and_missing_session(self):
        identifier = "a" * 32
        directory = self.directory / identifier
        directory.mkdir()
        turn = directory / ("b" * 32 + ".json")
        turn.write_text('{"status":"complete"}')
        (directory / "private.txt").write_text("excluded")
        (directory / ("c" * 32 + ".json")).symlink_to(directory / "private.txt")
        async with TestClient(TestServer(create_app(self.settings()))) as client:
            base = "/api/sessions/" + identifier
            response = await client.get(base + "/capture")
            self.assertEqual(await response.json(),
                             {"active": False, "pending": False, "available": True, "capture": False})
            response = await client.get(base + "/capture.zip")
            with zipfile.ZipFile(io.BytesIO(await response.read())) as bundle:
                self.assertEqual(bundle.namelist(), ["turns/" + turn.name])
            response = await client.get("/api/sessions/" + "d" * 32 + "/capture.zip")
            self.assertEqual(response.status, 404)
            response = await client.get("/api/sessions/invalid/capture.zip")
            self.assertEqual(response.status, 404)

    # 验证达到写入限制或后台写入失败后仍能正常收尾
    async def test_limit_and_writer_failure_close_cleanly(self):
        with patch("studio.rtc.capture.LIMIT", 1):
            capture = RtcDiagnostics(self.directory, "limit")
            capture.event("second")
            await capture.close()
        manifest = json.loads((self.directory / "limit/rtc/manifest.json").read_text())
        self.assertTrue(manifest["truncated"])

        with self.assertLogs("studio.rtc.capture", level="ERROR"):
            capture = RtcDiagnostics(self.directory, "failure")
            capture.directory = self.directory / "missing"
            capture.sdp("offer", "v=0")
            await asyncio.wait_for(capture.close(), 3)
        self.assertIsNotNone(capture.error)


if __name__ == "__main__":
    unittest.main()
