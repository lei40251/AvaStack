# 第 11 课｜异步生成器与流式流水线

> 目标：掌握迭代器、同步/异步生成器、asyncio.Queue、生产者与消费者、背压和终止协议；读懂 Studio 的 LLM 分句到 TTS 的流。

## 一、与 JS/TS 的关键差异

| 主题 | JS/TS | Python |
| --- | --- | --- |
| 可迭代对象 | Symbol.iterator | __iter__ 返回迭代器 |
| 取得下一项 | iterator.next() 返回 {value, done} | next(iterator) 返回值，结束抛 StopIteration |
| 生成器 | function* / yield | def 中含 yield，调用得到生成器对象 |
| 异步迭代 | Symbol.asyncIterator、for await...of | __aiter__、__anext__、async for，结束为 StopAsyncIteration |
| 惰性序列 | generator 或 iterator helper | generator expression 和生成器；列表推导式立即创建列表 |
| 流与背压 | ReadableStream 有内部缓冲与拉取机制 | 异步生成器按需拉取，Queue(maxsize=N) 通过 await put 控制积压 |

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

## 二、Iterable、Iterator 和 Generator

列表可以多次遍历，每次 iter(list) 都可以得到新迭代器。迭代器通常只能沿当前游标前进。生成器实现迭代器协议，yield 暂停函数并保留局部状态。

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

输出 [1, 2, 3]、[0, 2, 4] []。生成器被消耗后需要重新创建；列表推导式 [n * 2 for ...] 一次性构造全部值。对大量 PCM 或文本片段，惰性读取可以避免先聚集全部数据。

## 三、异步生成器

```python
import asyncio

async def chunks():
    for part in ("你好", "。", "再见！"):
        await asyncio.sleep(0.01)
        yield part

async def main():
    async for part in chunks():
        print(part)

asyncio.run(main())
```

输出 你好、。、再见！。注意调用 chunks() 得到异步生成器，它不可以直接 await，也不同于普通 async def 协程。async for 依次等待下一项；要中途明确关闭资源型异步生成器，可使用 contextlib.aclosing，见第 12 课。

## 四、Queue 与流水线

有界队列在空时等待 get，在满时等待 put。maxsize=0 表示无界（不同于「容量为零」）。qsize 用于诊断当前积压。put_nowait / get_nowait 不等待，不能执行时分别抛 QueueFull / QueueEmpty。Queue 不自动判断生产结束；可约定唯一的 None 哨兵，或使用适用版本提供的关闭 API。Studio 使用哨兵，兼容 Python 3.12。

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

## 五、Studio 源码串读

1. [llm_client.py](../../services/studio/providers/llm_client.py) 的 _reply_chunks() 从 HTTP 响应逐行解析 SSE（data: JSON 与 [DONE]）。读取 delta.content 后 yield text，首个 token 被记入 trace。它是异步生成器。
2. queue_reply_sentences() 在 async with aclosing 中消费它，用 pending 累积跨片段文本，优先按句末标点分句，超长内容尝试在中途标点截断，再 await sentences.put。剩余可朗读内容在正常结束时入队，最后 put(None)。
3. [tts_client.py](../../services/studio/providers/tts_client.py) 的 synthesize_sentences() 使用海象运算符 := 在条件中赋值，直到取出 None。synthesize() 对 HTTP 二进制块调用 on_chunk_async。
4. [conversation.py](../../services/studio/session/conversation.py) 的 synthesize 内部协程通过 pcm.put 回调将 TTS 数据连接到 resample_reply，最后插入 PCM 结束哨兵。TaskGroup 在某一环节失败时统一取消其余任务。

注意正常结束与异常结束是两条路径：正常结束依靠哨兵传递，异常依靠 TaskGroup 取消等待中的任务。若不安排取消或结束信号，一个空队列可能令消费者长时间等待。

## 六、动手与验收

- 先用 list 和 generator 分别构造 1000 个字符串，预测何时计算每项。
- 在流水线示例扩大到 10 句，分别设置队列容量 1 和 4，记录 put 等待和首个播放时间。
- 模拟 TTS 异常，观察 TaskGroup 的取消如何结束等待 get 的消费者。
- 画出真实 Studio 中 sentences、pcm 和 RenderedReply.pcm 三个队列的位置，说明它们的生产者、消费者及结束方式。

- [ ] 能区分 iterable、iterator、generator，能解释 next 的结束行为。
- [ ] 能说明普通协程与异步生成器的区别，并正确使用 async for。
- [ ] 能说明有界 Queue 的背压、None 结束标记和异常处理。
- [ ] 能预测 JS/Python 迭代例题的结果并追踪真实流水线。

下一课：上下文管理与资源生命周期。
