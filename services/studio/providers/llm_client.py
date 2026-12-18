"""解析大模型增量文本并分句。"""

import json
import re
from contextlib import aclosing

from .errors import ProviderError

SENTENCE_END = re.compile(r"[。！？!?；;\n]+|\.(?=\s)")
CLAUSE_END = re.compile(r"[，、,：:\s]")
MAX_SENTENCE_CHARS = 48


class LLMClient:
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings

    # 解析 LLM 的 SSE 增量文本，统一处理上游失败与响应结束
    async def _reply_chunks(self, text, trace):
        headers = {}
        if self.settings.llm_key:
            headers["Authorization"] = "Bearer " + self.settings.llm_key
        async with self.http.post(
            self.settings.llm_url + "/chat/completions",
            headers=headers,
            json={
                "model": self.settings.llm_model,
                "stream": True,
                "max_tokens": 120,
                "messages": [
                    {"role": "system", "content": "请用简短、自然的中文回答。"},
                    {"role": "user", "content": text},
                ],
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
                        cut = max(
                            (m.end() for m in CLAUSE_END.finditer(prefix, MAX_SENTENCE_CHARS // 2)),
                            default=MAX_SENTENCE_CHARS,
                        )
                    else:
                        break
                    sentence, pending = pending[:cut].strip(), pending[cut:].lstrip()
                    if any(char.isalnum() for char in sentence):
                        await sentences.put(sentence)
        trace.mark("llm.end", characters=len("".join(chunks).strip()))
        if any(char.isalnum() for char in pending):
            await sentences.put(pending.rstrip())
        await sentences.put(None)
