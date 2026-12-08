import asyncio
import unittest
from types import SimpleNamespace

from aiohttp import ClientSession, WSMsgType, web
from aiohttp.test_utils import TestServer

from studio.providers import Providers
from studio.session import Session


class AsrStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_failure_marks_capture_ended(self):
        async def unavailable(*_):
            raise RuntimeError("FunASR unavailable")

        settings = SimpleNamespace(rtc_diagnostics=False, asr_session_streaming=True)
        session = Session(None, SimpleNamespace(stream_recognize=unavailable), settings, auto=True)
        with self.assertLogs("studio.session", level="WARNING"):
            session.attach(None)
            await session.asr_task
        await asyncio.gather(session.capture, return_exceptions=True)
        self.assertTrue(session.capture_ended)

    async def test_multiple_segments_then_eof_only_on_disconnect(self):
        controls = []
        pcm = []
        received = asyncio.Queue()

        async def recognize(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for message in ws:
                if message.type is WSMsgType.BINARY:
                    pcm.append(message.data)
                    if len(pcm) <= 2:
                        await ws.send_json({
                            "slice_type": 2, "index": len(pcm) - 1,
                            "text": "你好", "is_final": False,
                        })
                elif message.type is WSMsgType.TEXT:
                    controls.append(message.json())
                    if controls[-1]["is_speaking"] is False:
                        await ws.send_json({"is_final": True, "text": ""})
            return ws

        app = web.Application()
        app.router.add_get("/", recognize)
        audio = asyncio.Queue()
        async with TestServer(app) as server, ClientSession() as http:
            providers = Providers(http, SimpleNamespace(asr_url=server.make_url("/")))
            async with asyncio.timeout(5), asyncio.TaskGroup() as group:
                group.create_task(providers.stream_recognize(audio, "session", received.put_nowait))
                for index in range(2):
                    audio.put_nowait(bytes(1920))
                    self.assertEqual((await received.get())["index"], index)
                    self.assertEqual([event["is_speaking"] for event in controls], [True])
                audio.put_nowait(b"tail")
                audio.put_nowait(None)

        self.assertEqual(controls[0]["wav_name"], "session")
        self.assertEqual(controls[1:], [{"is_speaking": False, "is_end": True}])
        self.assertEqual(pcm[-1], b"tail")
