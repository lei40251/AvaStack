"""分句合成、PCM 回调与语音缓存。

功能：分句调用 TTS 合成 PCM，回调上层并缓存合成结果。
上游：providers/model_clients.py。
下游：providers/errors.py。
"""

from collections import OrderedDict  # 标准库 collections：容器类型

from .errors import ProviderError  # 项目内：统一异常 ProviderError


class TTSClient:
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        # OrderedDict 保留缓存访问顺序，实现最近最少使用的文本合成缓存
        self.tts_cache = OrderedDict()

    # 依次消费分句队列并合成 PCM，使文本生成与语音合成可以衔接运行
    # 按 LLM 分出的句子逐条合成并回调音频；异步 chunk 回调可流式交付更小的数据块
    async def synthesize_sentences(self, sentences, trace, on_pcm=None, *, on_chunk_async=None):
        total_bytes = 0
        # 海象运算符将队列取出的文本保存为 sentence；None 是 LLM 分句生产者正常结束的哨兵
        while (sentence := await sentences.get()) is not None:
            first = total_bytes == 0
            # 只在真正开始合成首句时标记 TTS 阶段起点与首块诊断
            if first:
                trace.mark("tts.start")
            pcm = await self.synthesize(
                sentence, trace, mark_first_bytes=first, on_chunk_async=on_chunk_async
            )
            total_bytes += len(pcm)
            # 整句合成结果回调是同步函数；若选择异步分块回调，合成过程中会持续 await 下游
            if on_pcm is not None:
                on_pcm(pcm)
        # 没有任何非空可播放音频时视为本轮失败
        if not total_bytes:
            raise ProviderError("tts_no_speakable_text")
        trace.mark("tts.end", bytes=total_bytes)

    async def synthesize(self, text, trace, on_chunk=None, *, mark_first_bytes=True, on_chunk_async=None):
        """读取 TTS 的单声道 s16le PCM，可将接收中的数据交给播放缓冲。"""
        # 语音缓存命中时不请求模型，将条目移至队尾成为最近访问的缓存
        if text in self.tts_cache:
            pcm = self.tts_cache[text]
            self.tts_cache.move_to_end(text)
            trace.mark("tts.cache_hit")
            if mark_first_bytes:
                trace.mark("tts.first_bytes")
            # 缓存中的整段 PCM 也需要通过对应回调送给播放缓冲区
            if on_chunk is not None:
                on_chunk(pcm)
            if on_chunk_async is not None:
                await on_chunk_async(pcm)
            return pcm
        # 向 TTS 服务用 HTTP 表单传递回复文字 tts_text 与音色 spk_id
        async with self.http.post(
            self.settings.tts_url + "/inference_sft",
            data={"tts_text": text, "spk_id": self.settings.tts_speaker},
        ) as response:
            response.raise_for_status()
            # PCM 为单声道16位小端；允许的字节数等于采样率 ×2字节×最大秒数
            audio = bytearray()
            max_audio_bytes = self.settings.tts_sample_rate * 2 * self.settings.tts_max_audio_seconds
            # iter_chunked 逐步读取网络数据，最多4096字节一块，网络分块不一定与音频样本边界对齐
            async for part in response.content.iter_chunked(4096):
                # 第一块到达记录首音字节时间，用于区分 TTS 等待与传输耗时
                if mark_first_bytes and not audio:
                    trace.mark("tts.first_bytes")
                # 可变 bytearray 累计数据；长度上限避免模型异常响应撑爆内存
                audio.extend(part)
                if len(audio) > max_audio_bytes:
                    # 说明：TTS 返回的音频超过了最大时长上限
                    raise ProviderError("tts_audio_too_long")
                # 分别支持同步和异步回调；异步 pcm.put 遇到满队列会暂停读取上游形成背压
                if on_chunk is not None:
                    on_chunk(part)
                if on_chunk_async is not None:
                    await on_chunk_async(part)
            # 16位 PCM 每个样本应占2字节，空响应或奇数长度无效
            if not audio or len(audio) % 2:
                raise ProviderError("tts_invalid_pcm")
            pcm = bytes(audio)
            if self.settings.tts_cache_size:
                # 将有效结果写入按文本索引的缓存；反复移除最久未使用的第一项控制内存容量
                self.tts_cache[text] = pcm
                self.tts_cache.move_to_end(text)
                while len(self.tts_cache) > self.settings.tts_cache_size:
                    self.tts_cache.popitem(last=False)
            return pcm
