# 外部模型服务的协议适配层，复用 Studio 的异步 HTTP 连接池
# FunASR 使用 WebSocket，LLM 使用 SSE，TTS 使用表单和裸 PCM，渲染服务返回 MP4
import asyncio
import io
import json
import re
import wave
from collections import OrderedDict
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import av

SENTENCE_END = re.compile(r"[。！？!?；;\n]+|\.(?=\s)")
CLAUSE_END = re.compile(r"[，、,：:\s]")
MAX_SENTENCE_CHARS = 48
ASR_END = {"is_speaking": False, "is_end": True}


# 保存解码后的视频数据与播放所需元信息
@dataclass
class RenderedVideo:
    frames: list
    fps: float
    loop: bool = False


# 统一表示模型服务的请求、协议或响应数据异常
class ProviderError(RuntimeError):
    pass


def asr_start(wav_name):
    return {
        "mode": "2pass", "wav_name": wav_name, "is_speaking": True,
        "wav_format": "pcm", "audio_fs": 16000, "chunk_size": [5, 10, 5],
        "chunk_interval": 10, "itn": False,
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


class Providers:
    """封装模型服务协议，将返回值转换为对话流程使用的文本、PCM 和视频帧。"""

    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        self.tts_cache = OrderedDict()

    async def stream_recognize(self, audio, session_id, on_segment):
        """持续发送会话 PCM，仅在收到输入结束标记后发送 FunASR EOF。"""
        async with self.http.ws_connect(self.settings.asr_url, heartbeat=30,
                                        max_msg_size=256 * 1024) as ws:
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
                            if on_endpoint is not None and not stopping.is_set() and event.get("is_final") is False:
                                on_endpoint()
                                on_endpoint = None
                        if text:
                            trace.asr_preview = ("".join(segments) + partial)[-500:]
                        if stopping.is_set() and event.get("is_final") and (
                            event.get("is_end") or mode != "2pass-online"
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

    # 解析 LLM 的 SSE 增量文本，统一处理上游失败与响应结束
    async def _reply_chunks(self, text, trace):
        headers = {}
        if self.settings.llm_key:
            headers["Authorization"] = "Bearer " + self.settings.llm_key
        async with self.http.post(
            self.settings.llm_url + "/chat/completions",
            headers=headers,
            json={
                "model": self.settings.llm_model, "stream": True, "max_tokens": 120,
                "messages": [{"role": "system", "content": "请用简短、自然的中文回答。"},
                             {"role": "user", "content": text}],
            },
        ) as response:
            response.raise_for_status()
            first_chunk = True
            has_text = False
            async for line in response.content:
                line = line.decode().strip()
                if line == "data: [DONE]":
                    break
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                if event.get("error"):
                    raise ProviderError("llm_returned_error")
                choices = event.get("choices") or []
                text = choices[0].get("delta", {}).get("content") if choices else None
                if text:
                    if first_chunk:
                        trace.mark("llm.first_token")
                        first_chunk = False
                    has_text = has_text or bool(text.strip())
                    trace.reply_preview = (trace.reply_preview + text)[-500:]
                    yield text
            if not has_text:
                raise ProviderError("llm_empty_response")

    # 收集流式 LLM 片段并合并为完整回复文本
    async def reply(self, text, trace):
        return "".join([chunk async for chunk in self._reply_chunks(text, trace)]).strip()

    async def queue_reply_sentences(self, text, trace, sentences):
        """按标点切分流式回复，超长片段优先在分句标点处截断。"""
        trace.mark("llm.start")
        chunks = []
        pending = ""
        async with aclosing(self._reply_chunks(text, trace)) as reply_chunks:
            async for chunk in reply_chunks:
                chunks.append(chunk)
                pending = (pending + chunk).lstrip()
                while pending:
                    end = SENTENCE_END.search(pending)
                    if end and end.end() <= MAX_SENTENCE_CHARS:
                        cut = end.end()
                    elif len(pending) >= MAX_SENTENCE_CHARS:
                        prefix = pending[:MAX_SENTENCE_CHARS]
                        cut = max((m.end() for m in CLAUSE_END.finditer(prefix, MAX_SENTENCE_CHARS // 2)),
                                  default=MAX_SENTENCE_CHARS)
                    else:
                        break
                    sentence, pending = pending[:cut].strip(), pending[cut:].lstrip()
                    if any(char.isalnum() for char in sentence):
                        await sentences.put(sentence)
        trace.mark("llm.end", characters=len("".join(chunks).strip()))
        if any(char.isalnum() for char in pending):
            await sentences.put(pending.rstrip())
        await sentences.put(None)

    # 依次消费分句队列并合成 PCM，使文本生成与语音合成可以衔接运行
    async def synthesize_sentences(self, sentences, trace, on_pcm=None, *, on_chunk_async=None):
        total_bytes = 0
        while (sentence := await sentences.get()) is not None:
            first = total_bytes == 0
            if first:
                trace.mark("tts.start")
            pcm = await self.synthesize(sentence, trace, mark_first_bytes=first, on_chunk_async=on_chunk_async)
            total_bytes += len(pcm)
            if on_pcm is not None:
                on_pcm(pcm)
        if not total_bytes:
            raise ProviderError("tts_no_speakable_text")
        trace.mark("tts.end", bytes=total_bytes)

    async def synthesize(self, text, trace, on_chunk=None, *, mark_first_bytes=True, on_chunk_async=None):
        """读取 TTS 的单声道 s16le PCM，可将接收中的数据交给播放缓冲。"""
        if text in self.tts_cache:
            pcm = self.tts_cache[text]
            self.tts_cache.move_to_end(text)
            trace.mark("tts.cache_hit")
            if mark_first_bytes:
                trace.mark("tts.first_bytes")
            if on_chunk is not None:
                on_chunk(pcm)
            if on_chunk_async is not None:
                await on_chunk_async(pcm)
            return pcm
        async with self.http.post(
            self.settings.tts_url + "/inference_sft",
            data={"tts_text": text, "spk_id": self.settings.tts_speaker},
        ) as response:
            response.raise_for_status()
            audio = bytearray()
            max_audio_bytes = self.settings.tts_sample_rate * 2 * self.settings.tts_max_audio_seconds
            async for part in response.content.iter_chunked(4096):
                if mark_first_bytes and not audio:
                    trace.mark("tts.first_bytes")
                audio.extend(part)
                if len(audio) > max_audio_bytes:
                    raise ProviderError("tts_audio_too_long")
                if on_chunk is not None:
                    on_chunk(part)
                if on_chunk_async is not None:
                    await on_chunk_async(part)
            if not audio or len(audio) % 2:
                raise ProviderError("tts_invalid_pcm")
            pcm = bytes(audio)
            if self.settings.tts_cache_size:
                self.tts_cache[text] = pcm
                self.tts_cache.move_to_end(text)
                while len(self.tts_cache) > self.settings.tts_cache_size:
                    self.tts_cache.popitem(last=False)
            return pcm

    # 读取会话待机画面，供首个流式渲染结果到达前使用。
    async def idle_video(self, url=None):
        async with self.http.get(url or self.settings.render_url + "/idle",
                                 timeout=aiohttp.ClientTimeout(total=2)) as response:
            response.raise_for_status()
            data = await response.read()
        video = await asyncio.to_thread(decode_video, data, native_size=True)
        return video.frames[0]

    # 将 PCM 包装为 WAV 发送给渲染服务，再解码返回的视频。
    async def render(self, pcm, trace):
        if not self.settings.render_url:
            trace.mark("render.demo_video")
            asset = Path(__file__).parents[1] / "assets" / "demo.mp4"
            return await asyncio.to_thread(decode_video, asset, loop=True)

        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setparams((1, 2, self.settings.tts_sample_rate, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        async with self.http.post(
            self.settings.render_url + "/render",
            data=stream.getvalue(),
            headers={"Content-Type": "audio/wav"},
        ) as response:
            response.raise_for_status()
            data = bytearray()
            async for part in response.content.iter_chunked(64 * 1024):
                if not data:
                    trace.mark("render.first_bytes")
                data.extend(part)
                if len(data) > 32 * 1024 * 1024:
                    raise ProviderError("render_video_too_large")
        return await asyncio.to_thread(decode_video, data, native_size=self.settings.demo_mode_picker)


# 从返回的 MP4 解出视频帧及时间信息，供固定节拍媒体轨读取
def decode_video(data, *, loop=False, native_size=False):
    source = str(data) if isinstance(data, Path) else io.BytesIO(data)
    with av.open(source) as container:
        stream = container.streams.video[0]
        fps = float(stream.average_rate or 25)
        if not 1 <= fps <= 60:
            raise ProviderError("render_invalid_fps")
        frames = []
        for frame in container.decode(stream):
            if len(frames) >= int(fps * 15) + 2:
                break
            frames.append(frame.reformat(width=frame.width if native_size else 480,
                                         height=frame.height if native_size else 270, format="yuv420p"))
    if not frames:
        raise ProviderError("render_no_frames")
    return RenderedVideo(frames, fps, loop=loop)
