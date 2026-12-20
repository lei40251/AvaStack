"""本地模拟模型协议，验证流式分句及不同音色之间的缓存隔离。"""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from studio.config import Settings
from studio.diagnostics import Trace
from studio.providers import ModelClients


class ModelClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_sentence_stream_and_voice_cache(self):
        requests = []

        async def recognize(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.assertEqual((await ws.receive_json())["audio_fs"], 16000)
            self.assertEqual(len(await ws.receive_bytes()), 1920)
            await ws.send_json({"index": 0, "slice_type": 2, "text": "你好", "is_final": False})
            self.assertTrue((await ws.receive_json())["is_end"])
            await ws.send_json({"is_final": True})
            return ws

        async def reply(request):
            body = await request.json()
            self.assertEqual(body["messages"][-1]["content"], "你好")
            event = {"choices": [{"delta": {"content": "第一句。第二句！"}}]}
            return web.Response(text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n")

        async def synthesize(request):
            form = await request.post()
            requests.append((form["spk_id"], form["tts_text"]))
            return web.Response(body=bytes(640))

        app = web.Application()
        app.router.add_get("/asr", recognize)
        app.router.add_post("/chat/completions", reply)
        app.router.add_post("/inference_sft", synthesize)
        async with TestServer(app) as server, ClientSession() as http, asyncio.timeout(5):
            url = str(server.make_url("/")).rstrip("/")
            with patch.dict(
                "os.environ", {"LLM_BASE_URL": url, "TURN_URL": "", "STUDIO_ICE_RELAY_ONLY": "0"}
            ):
                settings = replace(
                    Settings.load(),
                    asr_url=url + "/asr",
                    tts_url=url,
                    tts_speaker="A",
                    tts_cache_size=4,
                    llm_key="",
                )
            clients = ModelClients(http, settings)
            trace = Trace("test", "turn")
            audio = asyncio.Queue()
            for part in (bytes(640), bytes(1280)):
                audio.put_nowait(part)
            received = asyncio.Queue()
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(clients.asr.stream_recognize(audio, "session", received.put_nowait))
                text = (await received.get())["text"]
                audio.put_nowait(None)
            sentences = asyncio.Queue(maxsize=2)
            chunks = []
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(clients.llm.queue_reply_sentences(text, trace, sentences))
                tasks.create_task(clients.tts.synthesize_sentences(sentences, trace, chunks.append))
            self.assertEqual(chunks, [bytes(640), bytes(640)])
            await clients.tts.synthesize("第一句。", trace)
            other = ModelClients(http, replace(settings, tts_speaker="B"))
            await other.tts.synthesize("第一句。", trace)
            self.assertEqual(requests, [("A", "第一句。"), ("A", "第二句！"), ("B", "第一句。")])
