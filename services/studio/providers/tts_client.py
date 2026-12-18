"""分句合成、PCM 回调与语音缓存。"""

from collections import OrderedDict

from .errors import ProviderError


class TTSClient:
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        self.tts_cache = OrderedDict()

    # 依次消费分句队列并合成 PCM，使文本生成与语音合成可以衔接运行
    async def synthesize_sentences(self, sentences, trace, on_pcm=None, *, on_chunk_async=None):
        total_bytes = 0
        while (sentence := await sentences.get()) is not None:
            first = total_bytes == 0
            if first:
                trace.mark("tts.start")
            pcm = await self.synthesize(
                sentence, trace, mark_first_bytes=first, on_chunk_async=on_chunk_async
            )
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
