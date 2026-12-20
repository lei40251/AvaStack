# 第 11 课｜异步生成器与流式流水线

> 目标：掌握迭代器、同步/异步生成器、asyncio.Queue、生产者与消费者、背压和终止协议；读懂 Studio 的 LLM 分句到 TTS 的流。

## 一、Iterable、Iterator 和 Generator

列表可以多次遍历，每次 iter(list) 都可以得到新迭代器。迭代器通常只能沿当前游标前进。生成器实现迭代器协议，yield 暂停函数并保留局部状态。JS 用 Symbol.iterator 约定可迭代对象、iterator.next() 返回 {value, done}；Python 由 `__iter__` 返回迭代器，用 next(iterator) 取值，结束时抛 StopIteration。生成器在 JS 中是 function* 加 yield，在 Python 中则是含 yield 的 def，调用后得到生成器对象。

先看两段等价写法在生成器创建与取项上的差别。

```javascript
function* words() {
  console.log('produce')
  yield '你好'
}
const it = words()
console.log('created')
console.log(it.next())
console.log(it.next())
```

```python
def words():
    print("produce")
    yield "你好"

it = words()
print("created")
print(next(it))
try:
    next(it)
except StopIteration:
    print("done")
```

两者在创建时都不执行生成器函数体。JS 输出 created、produce、{value:'你好',done:false}、{value:undefined,done:true}；Python 输出 created、produce、你好、done。Python 的 for 会内部捕获 StopIteration。

```python
class Counter:
    def __init__(self, limit):
        self.limit = limit
        self.position = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self.position >= self.limit:
            raise StopIteration
        self.position += 1
        return self.position

print(list(Counter(3)))
values = (n * 2 for n in range(3))
print(list(values), list(values))
```

输出 [1, 2, 3]、[0, 2, 4] []。生成器被消耗后需要重新创建；列表推导式 [n * 2 for ...] 一次性构造全部值，而 JS 的 generator 或 iterator helper 与 Python 的生成器表达式一样按需取值。对大量 PCM 或文本片段，惰性读取可以避免先聚集全部数据。

## 二、异步生成器

**示例：从 HTTP 的 SSE 流到 Python 异步生成器**（[services/studio/providers/llm_client.py](../../services/studio/providers/llm_client.py#L47-L70)）

```python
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
```

`async for` 每次读取一行响应字节；decode 后跳过非数据行，遇到结束标记时 break。每个有效文本增量通过 `yield text` 交给下游，此时生成器暂停，下游再次请求时才恢复。若完全没有可用文本，生成器消费到末尾时会抛出 ProviderError。JS 侧常用 Symbol.asyncIterator 与 for await...of 消费异步流，Python 则由 `__aiter__`、`__anext__` 支撑 async for，迭代结束以 StopAsyncIteration 表示。

读这段解析逻辑时，可以想想：给定三行 `data: {"choices":[{"delta":{"content":"你好"}}]}`、空行及 `data: [DONE]`，下游会收到几个文本片段？

项目里也可以完整消费同一个异步生成器（[llm_client.py](../../services/studio/providers/llm_client.py#L74-L75)）

```python
async def reply(self, text, trace):
    return "".join([chunk async for chunk in self._reply_chunks(text, trace)]).strip()
```

reply() 通过异步列表推导式逐项读取 _reply_chunks()，最后 join 拼成完整文本。直接调用 _reply_chunks() 得到异步生成器，不能直接 await；reply() 则是普通异步函数，await 它会得到最终字符串。中途退出时可通过 aclosing 显式关闭生成器，第 12 课展开。

## 三、Queue 与流水线

有界队列在空时等待 get，在满时等待 put。maxsize=0 表示无界（不同于「容量为零」）。qsize 用于诊断当前积压。put_nowait / get_nowait 不等待，不能执行时分别抛 QueueFull / QueueEmpty。Queue 不自动判断生产结束；可约定唯一的 None 哨兵，或使用适用版本提供的关闭 API。Studio 使用哨兵，兼容 Python 3.12。JS 的 ReadableStream 自带内部缓冲与拉取机制；Python 的异步生成器按需拉取，Queue(maxsize=N) 则通过 await put 控制积压。

LLM 是 sentences 队列的真实生产者（[llm_client.py](../../services/studio/providers/llm_client.py#L77-L114)）

```python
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
```

pending 保存可能跨多个增量的文本。分句成立时 put(sentence)，如果队列已满便暂停。正常消费完模型输出后还要入队剩余句子，再写入 None 通知 TTS 退出。

**示例：队列如何把句子传给 TTS**（[services/studio/providers/tts_client.py](../../services/studio/providers/tts_client.py#L17-L35)）

```python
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
```

`:=` 将等待队列的结果赋给 sentence，再判断是否为 None。每句被送入 synthesize，回调 `on_chunk_async` 由调用者提供，可将 PCM 分块写入下一阶段。None 是结束哨兵，空字符串与 None 有不同含义。全部结束后记录合成字节数。

读这段消费逻辑时，可以想想：队列暂时为空和读到 None 的行为分别是什么？联系上一课的有界队列解释慢速消费者如何限制生产速度。

正常结束依靠哨兵从 LLM 传到 TTS，再通过 Conversation.stream_reply() 的 pcm.put(None) 通知重采样和播放；异常依靠 TaskGroup 取消等待中的任务。

## 四、动手与验收

以下独立实验按上面的真实生产、消费和结束流程模拟分句与 PCM 队列，便于调整队列容量观察背压。

```python
import asyncio

async def chunks():
    for part in ("你好", "。", "今天", "不错！", "欢迎", "！", "再见", "。"):
        await asyncio.sleep(0.005)
        yield part

async def llm(sentences):
    pending = ""
    async for part in chunks():
        pending += part
        if pending.endswith(("。", "！")):
            print("sentence", pending)
            await sentences.put(pending)
            pending = ""
    if pending:
        await sentences.put(pending)
    await sentences.put(None)

async def tts(sentences, pcm):
    while (sentence := await sentences.get()) is not None:
        await asyncio.sleep(0.005)
        print("tts", sentence)
        await pcm.put(sentence.encode("utf-8"))  # 仅模拟载荷
    await pcm.put(None)

async def play(pcm):
    while (chunk := await pcm.get()) is not None:
        await asyncio.sleep(0.03)
        print("play", chunk.decode("utf-8"))

async def main():
    sentences = asyncio.Queue(maxsize=1)
    pcm = asyncio.Queue(maxsize=1)
    async with asyncio.TaskGroup() as group:
        group.create_task(llm(sentences))
        group.create_task(tts(sentences, pcm))
        group.create_task(play(pcm))

asyncio.run(main())
```

观察第一句在所有文本生成结束前已可以合成并播放。例子中 UTF-8 字节仅代表模拟音频载荷，不是 PCM。增加分片数量、延长播放时间，在 put 前后记录 perf_counter，观察生产者何时因队列满而暂停。多个消费者需要适当的结束策略，不能默认一个 None 能唤醒全部消费者。

- 先用 list 和 generator 分别构造 1000 个字符串，预测何时计算每项。
- 在流水线示例扩大到 10 句，分别设置队列容量 1 和 4，记录 put 等待和首个播放时间。
- 模拟 TTS 异常，观察 TaskGroup 的取消如何结束等待 get 的消费者。
- 画出真实 Studio 中 sentences、pcm 和 RenderedReply.pcm 三个队列的位置，说明它们的生产者、消费者及结束方式。

- [ ] 能区分 iterable、iterator、generator，能解释 next 的结束行为。
- [ ] 能说明普通协程与异步生成器的区别，并正确使用 async for。
- [ ] 能说明有界 Queue 的背压、None 结束标记和异常处理。
- [ ] 能预测 JS/Python 迭代例题的结果并追踪真实流水线。

下一课：上下文管理与资源生命周期。
