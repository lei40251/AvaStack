"""解析大模型增量文本并分句。

功能：解析大模型 SSE 流式增量文本，并按规定把回复分句。
上游：providers/model_clients.py。
下游：providers/errors.py。
"""

import json  # 标准库 json：JSON 解析与序列化
import re  # 标准库 re：正则表达式
from contextlib import aclosing  # 标准库 contextlib：上下文管理工具

from .errors import ProviderError  # 项目内：统一异常 ProviderError

# 正则匹配中英文句末标点、换行以及后接空白的英文句号；供流式分句快速定位截断位置
SENTENCE_END = re.compile(r"[。！？!?；;\n]+|\.(?=\s)")
# 无句末标点的长段允许在逗号、冒号、空白等分句处切断，最多尽量按48字符处理
CLAUSE_END = re.compile(r"[，、,：:\s]")
MAX_SENTENCE_CHARS = 48


class LLMClient:
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings

    # 解析 LLM 的 SSE 增量文本，统一处理上游失败与响应结束
    # 这是异步生成器：请求一次 LLM 后持续 yield 增量文本片段，调用方用 async for 接收
    async def _reply_chunks(self, text, trace):
        headers = {}
        if self.settings.llm_key:
            headers["Authorization"] = "Bearer " + self.settings.llm_key
        # OpenAI 兼容 HTTP 接口以 JSON 提交模型名、stream 模式和上下文消息
        async with self.http.post(
            self.settings.llm_url + "/chat/completions",
            headers=headers,
            json={
                "model": self.settings.llm_model,
                "stream": True,
                # max_tokens 限制模型生成量；system 指令约束回复风格，user 是当前 ASR 最终文本
                "max_tokens": 120,
                "messages": [
                    {"role": "system", "content": "请用简短、自然的中文回答。"},
                    {"role": "user", "content": text},
                ],
            },
        ) as response:
            # raise_for_status 检查非成功 HTTP 状态，出现错误时直接抛异常
            response.raise_for_status()
            first_chunk = True
            has_text = False
            # 服务端 SSE 以 data: 开头逐行传输事件；decode 将字节串转换为文字，strip 去除行末换行
            async for line in response.content:
                line = line.decode().strip()
                # [DONE] 是流结束哨兵；其他非 data 行（空行或 SSE 注释）无需处理
                if line == "data: [DONE]":
                    break
                if not line.startswith("data:"):
                    continue
                # 去掉前缀 data: 后解析 JSON，OpenAI 增量正文位于 choices[0].delta.content
                event = json.loads(line[5:])
                if event.get("error"):
                    # 说明：LLM 返回 error 字段，本轮生成失败
                    raise ProviderError("llm_returned_error")
                choices = event.get("choices") or []
                text = choices[0].get("delta", {}).get("content") if choices else None
                # 只处理非空片段；首片记录时延，字幕预览限制为末尾500字符
                if text:
                    if first_chunk:
                        trace.mark("llm.first_token")
                        first_chunk = False
                    has_text = has_text or bool(text.strip())
                    trace.reply_preview = (trace.reply_preview + text)[-500:]
                    # yield 返回一个片段后暂停该生成器，消费者下一次请求才继续读响应
                    yield text
            if not has_text:
                # 说明：LLM 回复中没有任何非空白文本
                raise ProviderError("llm_empty_response")

    # 收集流式 LLM 片段并合并为完整回复文本
    # 完整回复模式用异步列表推导式收集全部片段，再 join 合并为字符串
    async def reply(self, text, trace):
        return "".join([chunk async for chunk in self._reply_chunks(text, trace)]).strip()

    async def queue_reply_sentences(self, text, trace, sentences):
        """按标点切分流式回复，超长片段优先在分句标点处截断。"""
        trace.mark("llm.start")
        # chunks 保存全部片段用于总长度，pending 留下尚不足一句的临时文字
        chunks = []
        pending = ""
        # aclosing 保证生成器提前退出或异常时调用 aclose，释放底层 HTTP 流
        async with aclosing(self._reply_chunks(text, trace)) as reply_chunks:
            async for chunk in reply_chunks:
                chunks.append(chunk)
                pending = (pending + chunk).lstrip()
                # 一块增量可能含多句，循环尽量把完整句子送给 TTS
                while pending:
                    end = SENTENCE_END.search(pending)
                    # 正常句末不超过48字符时用正则命中的结束位置切句
                    if end and end.end() <= MAX_SENTENCE_CHARS:
                        cut = end.end()
                    # 超长段优先寻找后半段的分句标点，若没有合适位置就以48字符硬切
                    elif len(pending) >= MAX_SENTENCE_CHARS:
                        prefix = pending[:MAX_SENTENCE_CHARS]
                        # 生成器表达式提供所有命中位置；max 的 default 防止空序列抛异常
                        cut = max(
                            (m.end() for m in CLAUSE_END.finditer(prefix, MAX_SENTENCE_CHARS // 2)),
                            default=MAX_SENTENCE_CHARS,
                        )
                    # 剩余文字不够成句且未达到长度限制，等待 LLM 下一增量继续拼接
                    else:
                        break
                    # 解包两个结果同时更新本次切句和未消费的剩余文字
                    sentence, pending = pending[:cut].strip(), pending[cut:].lstrip()
                    # 纯标点或空白无需语音合成；await put 在有界队列满时等待 TTS 消费
                    if any(char.isalnum() for char in sentence):
                        await sentences.put(sentence)
        # 模型正常结束后记录总字符数、提交最后一段，再通过 None 通知消费者结束
        trace.mark("llm.end", characters=len("".join(chunks).strip()))
        if any(char.isalnum() for char in pending):
            await sentences.put(pending.rstrip())
        await sentences.put(None)
