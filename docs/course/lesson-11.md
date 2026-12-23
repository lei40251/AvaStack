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

**示例：从 HTTP 的 SSE 流到 Python 异步生成器**（[services/studio/providers/llm_client.py](../../services/studio/providers/llm_client.py#L52-L76)）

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

项目里也可以完整消费同一个异步生成器（[llm_client.py](../../services/studio/providers/llm_client.py#L81-L82)）

```python
async def reply(self, text, trace):
    return "".join([chunk async for chunk in self._reply_chunks(text, trace)]).strip()
```

reply() 通过异步列表推导式逐项读取 _reply_chunks()，最后 join 拼成完整文本。直接调用 _reply_chunks() 得到异步生成器，不能直接 await；reply() 则是普通异步函数，await 它会得到最终字符串。中途退出时可通过 aclosing 显式关闭生成器，第 12 课展开。

## 三、Queue 与流水线

有界队列在空时等待 get，在满时等待 put。maxsize=0 表示无界（不同于「容量为零」）。qsize 用于诊断当前积压。put_nowait / get_nowait 不等待，不能执行时分别抛 QueueFull / QueueEmpty。Queue 不自动判断生产结束；可约定唯一的 None 哨兵，或使用适用版本提供的关闭 API。Studio 使用哨兵，兼容 Python 3.12。JS 的 ReadableStream 自带内部缓冲与拉取机制；Python 的异步生成器按需拉取，Queue(maxsize=N) 则通过 await put 控制积压。

LLM 是 sentences 队列的真实生产者（[llm_client.py](../../services/studio/providers/llm_client.py#L84-L121)）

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

**示例：队列如何把句子传给 TTS**（[services/studio/providers/tts_client.py](../../services/studio/providers/tts_client.py#L22-L40)）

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

<a id="class-notes"></a>
## 四、课堂记录与答疑（2026-12-22）

本次完成了讲解、读源码和随堂推演。下列时刻按题设计算，未实测。独立编程验收暂缓，保留在[第五节](#practice)。

### 11.1–11.2 从暂停位置继续执行

随堂题①先用 `next(g)` 取出 1，再用 `for` 遍历同一个生成器。预测正确，输出为 `D A 1 E B 2 C F`。第二次取值从第一个 `yield` 后面继续。取到 2 后，循环再请求一次，才会执行最后的 `print("C")` 并结束。

随堂题②改用 `async for`，生成器每次等待 1 秒，消费者每次等待 2 秒，共两项。预测正确，输出为 `D A 1 B 2 C E`，共约 6 秒。和 JS 的 `for await...of` 一样，循环体处理完当前项才请求下一项。仅靠 `yield` 不会让两段工作同时进行。

### 11.3–11.5 空队列、满队列与结束信号

| 随堂题 | 推演结果 | 关键原因 |
| --- | --- | --- |
| ③ 入队 1、2，取一个并打印队长，入队 3，再取三次 | 输出 `1 1 2 3`，无法打印“结束” | 最后一次 `get()` 等待新数据。JS 空数组的 `shift()` 会立即返回 `undefined` |
| ④ 每秒生产一个数，每个数消费 2 秒 | `range(3)` 固定生成 0、1、2。第 1 秒开始消费，第 7 秒结束 | 漏算了首项等待时间。删掉 `put(None)` 后，第三项仍能处理完，随后卡在下一次 `get()` |
| ⑤ 容量为 2，先连续放三项，再取一项 | 只打印 A、B | 第三次 `put()` 等待空位，同一协程执行不到后面的 `get()` |
| ⑤ 变式，另一个任务在第 2 秒取一项 | 输出 `A B 1 C 结束`，剩余 `[2, 3]` | `gather()` 等待任务完成，队列可以还有数据 |

### 11.6 大模型回复在哪里结束？

课堂疑问是“没有看到结束标准，调用方能拿到结果吗？”沿调用链看，有三处结束条件。

1. `_reply_chunks()` 读到 `data: [DONE]` 就跳出读取循环，HTTP 响应正常读完也能结束循环。若整轮没有有效文本，项目会抛出异常。
2. 异步生成器正常执行完毕时，消费端的 `async for` 自动处理 `StopAsyncIteration`。
3. 分句任务正常完成时主动放入 `None`，通知 TTS。队列自身无法判断以后还有没有数据。

随堂题⑥假设首片在 0.5 秒到达，完整回复在 5 秒结束。`await reply(...)` 要等约 5 秒，因为它先收集全部片段再拼接。在循环内写 `return chunk` 约 0.5 秒就返回，后续片段不会交给调用方。换成 `yield chunk` 后，调用方改用 `async for` 逐片接收。

### 11.7 一个片段里有几句话？

随堂题⑦最容易混淆的是本次收到的 `chunk` 和上轮保留的 `pending`。切句后执行 `pending = pending[cut:].lstrip()`，下轮只拼接尚未送出的部分。

| 收到的片段 | 拼接后 | 本轮依次入队 | 剩余文字 |
| --- | --- | --- | --- |
| `你好` | 你好 | 无 | 你好 |
| `。今天` | 你好。今天 | 你好。 | 今天 |
| `天气不错！你` | 今天天气不错！你 | 今天天气不错！ | 你 |
| `觉得呢` | 你觉得呢 | 无 | 你觉得呢 |
| 流正常结束 | — | `你觉得呢`、`None` | 已提交尾句 |

**课堂追问：“if 也可以实现 while 多次切分的功能吧？”**

可以借外层 `async for` 在多轮中切分。两种写法收到片段时都会立即尝试切句。差别在于**本轮能切几次**。假设最后一个片段是 `你好。谢谢。再见。`：

- 内层用 `while`，本轮依次送出三句。
- 每轮只用一次 `if`，本轮送出“你好。”，收尾逻辑会把“谢谢。再见。”合为一项。即使后面还有新片段，第二句也得等下一轮。

直接替换关键字还有一个问题。原来的 `break` 用来退出内层循环，移除内层循环后它会退出外层 `async for`，可能提前停止读取。讲义第五节的简化实验只检查末尾标点，不能覆盖这个多句场景。

### 11.8–11.10 TTS 怎样取句子、交付音频？

随堂题⑧把 `["你好", "", "世界", None]` 依次放入队列。每次先取值，再判断是否继续。

| 循环条件 | 进入循环体的值 | 退出后队列剩余 |
| --- | --- | --- |
| `while (text := await q.get()) is not None:` | `"你好"`、`""`、`"世界"` | `[]` |
| `while text := await q.get():` | `"你好"` | `["世界", None]` |

第二种写法已经取走空字符串。它的真值为假，因此退出，连最后的哨兵也还留在队列中。

随堂题⑨判断正确。`def test(a, b=2, *, c=3, d=4)` 中只有前两个参数能按位置传递。`test(1, 5, 6)` 抛出 `TypeError`，而 `test(1, 5, d=9, c=8)` 合法。项目用 `on_chunk_async=pcm.put` 明确指定回调。

随堂题⑩中，`await produce(handle)` 输出 `0 2 4`。`handle()` 缺少参数，调用时就报错。更容易漏掉的是回调内部的 `await`。JS 调用异步函数会立即开始执行函数体，Python 调用协程函数只创建协程对象。直接丢弃 `callback(i)` 的结果不会执行回调，通常还会收到未等待协程的警告。

复习题输出 `C A B 100`，预测正确。`result = test()` 保存协程对象，`value = await result` 才取得返回值 100。同理，传递 `pcm.put` 后，下游执行 `await on_chunk_async(data)` 才把数据放入队列。

### 11.11 沿流水线推算播放时间

[Conversation.stream_reply()](../../services/studio/session/conversation.py#L46-L69) 用一个 `TaskGroup` 启动四个任务。实际的 `sentences` 最多缓存 2 句，`pcm` 最多缓存 4 个音频块。一句话可以产生多个音频块。

```text
LLM 分句 → sentences → TTS 分块合成 → pcm → 重采样与入队 → reply.pcm → 播放
```

课堂题简化为每句一个音频项。LLM 每秒生成一句，TTS 每句合成 2 秒。三个阶段并发，每个阶段内部逐项处理。

| 句子 | 生成完成 | 合成区间 | 每句播放 1 秒 | 每句播放 3 秒 |
| --- | --- | --- | --- | --- |
| 第一条 | 1 秒 | 1–3 秒 | 3–4 秒 | 3–6 秒 |
| 第二条 | 2 秒 | 3–5 秒 | 5–6 秒 | 6–9 秒 |
| 第三条 | 3 秒 | 5–7 秒 | 7–8 秒 | 9–12 秒 |

第一次推演把第二句播放时间算成第 4 秒。第 2 秒文字虽已到达，TTS 要到第 3 秒才空闲，所以第 5 秒才能播放。第二次正确算出第 3、6、9 秒开始播放，还要加上最后一句的 3 秒，合计 12 秒。

每项的开始时刻取“上游交付时刻”和“本阶段上一项完成时刻”中较晚的一个。各阶段耗时固定、每阶段单任务、每项依次经过所有阶段且忽略调度开销时，总耗时为 `各阶段耗时之和 + (项数 - 1) × 最慢阶段耗时`。

**正常结束与异常退出。** 删除 `await pcm.put(None)` 后，播放任务会等在下一次取值，任务组无法正常退出。若 TTS 在合成第二句时抛出 `ValueError`，任务组会取消仍在运行的其他任务，等待清理后抛出异常组。已经完成的 LLM 任务不受影响。

**背压会传到多远？** 在 100 句练习中，两个队列容量都设为 2，三阶段分别耗时 1、2、3 秒。文字队列先满。播放较慢使音频队列也填满，TTS 等待空位，无法继续取文字，最终 LLM 分句任务也会卡在 `put()`。这会暂停本地读取，远端模型何时减速还取决于网络缓冲和服务端实现。

**100 句有多大风险？** 按 16 kHz、16 bit、单声道、每句 3 秒估算，100 句原始 PCM 全部积压约占 9.6 MB。这个数是假设全部缓存的估算值。实际占用取决于积压量、音频格式和并发会话数。

<a id="practice"></a>
## 五、动手与验收（暂缓）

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
