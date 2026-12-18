"""FunASR 会话流与逐轮识别。"""

import asyncio
import json

import aiohttp

from .errors import ProviderError

ASR_END = {"is_speaking": False, "is_end": True}


def asr_start(wav_name):
    return {
        "mode": "2pass",
        "wav_name": wav_name,
        "is_speaking": True,
        "wav_format": "pcm",
        "audio_fs": 16000,
        "chunk_size": [5, 10, 5],
        "chunk_interval": 10,
        "itn": False,
    }


async def send_asr_pcm(ws, audio):
    pending = bytearray()
    while (part := await audio.get()) is not None:
        pending.extend(part)
        if len(pending) >= 1920:
            await ws.send_bytes(pending)
            pending.clear()
    if pending:
        await ws.send_bytes(pending)


class ASRClient:
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings

    async def stream_recognize(self, audio, session_id, on_segment):
        """持续发送会话 PCM，仅在收到输入结束标记后发送 FunASR EOF。"""
        async with self.http.ws_connect(self.settings.asr_url, heartbeat=30, max_msg_size=256 * 1024) as ws:
            await ws.send_json(asr_start(session_id))
            stopping = asyncio.Event()
            async with asyncio.timeout(None) as deadline:

                async def send():
                    await send_asr_pcm(ws, audio)
                    stopping.set()
                    deadline.reschedule(asyncio.get_running_loop().time() + 3)
                    await ws.send_json(ASR_END)

                async with asyncio.TaskGroup() as group:
                    group.create_task(send())
                    async for message in ws:
                        if message.type is not aiohttp.WSMsgType.TEXT:
                            continue
                        event = json.loads(message.data)
                        if event.get("error"):
                            raise ProviderError("asr_failed")
                        if event.get("is_final") is True:
                            if stopping.is_set():
                                return
                            continue
                        if not stopping.is_set():
                            on_segment(event)
                    raise ProviderError("asr_closed_before_final")

    async def recognize(self, audio, trace, *, on_endpoint=None):
        """并行发送麦克风 PCM 和接收 2pass 结果，返回离线终稿。"""
        async with self.http.ws_connect(self.settings.asr_url, max_msg_size=256 * 1024) as ws:
            await ws.send_json(asr_start(trace.identifier))
            stopping = asyncio.Event()
            segments = []
            first = True
            partial = ""
            async with asyncio.timeout(None) as deadline:

                async def send_audio():
                    await send_asr_pcm(ws, audio)
                    stopping.set()
                    # 从本地录音结束开始计算等待终稿的超时。
                    deadline.reschedule(asyncio.get_running_loop().time() + 8)
                    await ws.send_json(ASR_END)

                sender = asyncio.create_task(send_audio())
                finalized = False
                try:
                    async for message in ws:
                        if message.type is not aiohttp.WSMsgType.TEXT:
                            continue
                        event = json.loads(message.data)
                        text = (event.get("text") or "").strip()
                        mode = event.get("mode")
                        if event.get("error"):
                            raise ProviderError("asr_failed")
                        if text and first:
                            trace.mark("asr.first_text")
                            first = False
                        if text and mode == "2pass-online":
                            partial += text
                        elif text and mode == "2pass-offline":
                            # 离线段落取代相应的在线预览，避免叠加两份识别文本。
                            segments.append(text)
                            partial = ""
                            # 输入仍打开时，带文本的非终稿离线段表示 FunASR 已检测到句尾。
                            if (
                                on_endpoint is not None
                                and not stopping.is_set()
                                and event.get("is_final") is False
                            ):
                                on_endpoint()
                                on_endpoint = None
                        if text:
                            trace.asr_preview = ("".join(segments) + partial)[-500:]
                        if (
                            stopping.is_set()
                            and event.get("is_final")
                            and (event.get("is_end") or mode != "2pass-online")
                        ):
                            finalized = True
                            break
                    if not finalized:
                        raise ProviderError("asr_closed_before_final")
                    await sender
                finally:
                    sender.cancel()
                    await asyncio.gather(sender, return_exceptions=True)
            if not segments:
                raise ProviderError("asr_no_speech")
            trace.asr_preview = "".join(segments)[-500:]
            return "".join(segments)
