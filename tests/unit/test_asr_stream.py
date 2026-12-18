import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import ClientSession, WSMsgType, web
from aiohttp.test_utils import TestServer

from studio.media import StudioTrack
from studio.providers import ModelClients
from studio.session import Session


class AsrStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_online_segment_interrupts_playback_and_submits_full_text_once(self):
        submitted = asyncio.Queue()
        pending = asyncio.Event()
        entered_tts = asyncio.Event()

        async def reply(text, trace):
            submitted.put_nowait(text)
            return text

        async def synthesize(text, trace, on_pcm):
            if text == "先讲一个故事":
                on_pcm(b"\x01\x01" * 22050)
                entered_tts.set()
            await pending.wait()

        with TemporaryDirectory() as directory:
            settings = SimpleNamespace(rtc_diagnostics=False, asr_session_streaming=True,
                                       data_dir=Path(directory), render_url="", demo_mode_picker=True,
                                       tts_sentence_streaming=False, tts_sample_rate=22050)
            video = SimpleNamespace(frames=[object()])
            connection = SimpleNamespace(rtp_snapshot=AsyncMock(return_value=[]), close=AsyncMock(),
                                         connected=True, trace_fields=dict)
            providers = SimpleNamespace(
                llm=SimpleNamespace(reply=reply),
                tts=SimpleNamespace(synthesize=synthesize),
                renderer=SimpleNamespace(render=AsyncMock(return_value=video)),
            )
            session = Session(connection, providers, settings, auto=True)
            self.addAsyncCleanup(session.close)
            audio = StudioTrack(session, "audio")

            async with asyncio.timeout(5):
                session.on_asr_segment({"index": 0, "slice_type": 2, "text": "先讲一个故事"})
                self.assertEqual(await submitted.get(), "先讲一个故事")
                await entered_tts.wait()
                old_turn, old_job = session.current_turn, session.turn_task
                await asyncio.sleep(max(0, session.playback.starts - asyncio.get_running_loop().time()))
                self.assertTrue(bytes((await audio.recv()).planes[0]).strip(b"\0"))

                session.on_asr_segment({"index": 1, "slice_type": 0, "text": " "})
                self.assertIs(session.current_turn, old_turn)
                self.assertIsNotNone(session.playback)

                session.on_asr_segment({"index": 1, "slice_type": 0, "text": "等一下"})
                new_turn = session.current_turn
                self.assertIsNot(new_turn, old_turn)
                self.assertTrue(new_turn.recording)
                self.assertIsNone(session.playback)
                self.assertFalse(bytes((await audio.recv()).planes[0]).strip(b"\0"))
                self.assertTrue(submitted.empty())

                session.on_asr_segment({"index": 0, "slice_type": 2, "text": "旧结果"})
                session.on_asr_segment({"index": 1, "slice_type": 1, "text": "帮我"})
                final = {"index": 1, "slice_type": 2, "text": "等一下，帮我查明天"}
                session.on_asr_segment(final)
                session.on_asr_segment(final)
                self.assertEqual(await submitted.get(), final["text"])
                self.assertEqual(new_turn.trace.asr_preview, final["text"])
                self.assertTrue(submitted.empty())
                self.assertTrue(old_job.cancelled())
                self.assertEqual(old_turn.trace.status, "cancelled")
                self.assertIn("reply.interrupted", [event["stage"] for event in old_turn.trace.events])
                await session.close()

    async def test_connect_failure_marks_capture_ended(self):
        async def unavailable(*_):
            raise RuntimeError("FunASR unavailable")

        settings = SimpleNamespace(rtc_diagnostics=False, asr_session_streaming=True)
        session = Session(None, SimpleNamespace(asr=SimpleNamespace(stream_recognize=unavailable)), settings, auto=True)
        with self.assertLogs("studio.session", level="WARNING"):
            session.attach(None)
            await session.asr_task
        await asyncio.gather(session.audio_capture_task, return_exceptions=True)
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
            providers = ModelClients(http, SimpleNamespace(asr_url=server.make_url("/")))
            async with asyncio.timeout(5), asyncio.TaskGroup() as group:
                group.create_task(providers.asr.stream_recognize(audio, "session", received.put_nowait))
                for index in range(2):
                    audio.put_nowait(bytes(1920))
                    self.assertEqual((await received.get())["index"], index)
                    self.assertEqual([event["is_speaking"] for event in controls], [True])
                audio.put_nowait(b"tail")
                audio.put_nowait(None)

        self.assertEqual(controls[0]["wav_name"], "session")
        self.assertEqual(controls[1:], [{"is_speaking": False, "is_end": True}])
        self.assertEqual(pcm[-1], b"tail")
