# 第 10 课｜并发与任务编排

> 本课目标：掌握 `asyncio.TaskGroup` 与 `create_task`，用 `Conversation.stream_reply()` 理解 Studio 如何同时跑多路流水（LLM 分句、TTS 合成、渲染、播放）。

---

## 一、回顾上一课

第 9 课学了 `async def`、`await`、事件循环，并对照了 JS 的 async 模型——两者几乎一样。这节课往前一步：**多个协程如何同时运行、如何协同**。

场景：用户说了一句话，Studio 要生成回复。这个过程中有四件事要并发做——LLM 边生成边分句、TTS 边合成语音、渲染器配口型画面、媒体轨把结果播出去。它们不是排队做，而是**流水线上同时跑**。

---

## 二、create_task：把协程交给事件循环

`await some_coroutine()` 是"等它完成"。但如果你想让一个协程**在后台跑起来**，同时自己继续干别的，就用 `create_task`：

```python
task = asyncio.create_task(some_coroutine())
# 此刻 some_coroutine 已经在后台运行，当前函数继续往下走
```

**对照 JS**：JS 里调用一个 `async function` 会**立即开始执行**并返回一个 Promise；而 Python 里调用 `async def` 定义的函数**只是创建协程对象，不会执行**，必须 `create_task()` 或 `await` 才真正跑起来。这是 Python 与 JS 一个关键差异——**Python 协程是惰性的**。

```javascript
// JS：调用即开始执行
const p = taskA()   // Promise 已经在跑
```

```python
# Python：调用不执行，需显式调度
coro = task_a()                    # 只是创建，没执行
task = asyncio.create_task(coro)   # 现在才开始跑
```

`create_task` 返回的是 `Task` 对象，≈ JS 的 Promise：可以 `await task` 取结果，也可以 `task.cancel()` 取消（≈ JS 的 `AbortController`）。

---

## 三、TaskGroup：结构化并发

裸用 `create_task` 有个问题：任务散落各处，一个失败其他的可能没人管、没人收尾。`TaskGroup` 解决这个——它把一组任务**组织成一个整体**：

```python
async with asyncio.TaskGroup() as group:
    group.create_task(task_a())
    group.create_task(task_b())
    group.create_task(task_c())
# 离开 with 时，所有任务都完成才继续
```

两条关键性质：

1. **自动等待**：离开 `async with` 块时，所有组内任务都跑完才往下走，不用逐个 `await`；
2. **失败即取消**：任何一个任务抛异常，整个 group 的其他任务会被**自动取消**，然后异常统一抛出。

**对照 JS**：`TaskGroup` ≈ `Promise.all([...])` 的加强版。

```javascript
// JS：Promise.all 并发，任一失败则整体 reject，但其他 Promise 不会被取消
try {
  await Promise.all([taskA(), taskB(), taskC()])
} catch (e) { /* 其他任务可能还在后台跑 */ }
```

```python
# Python：TaskGroup 并发，任一失败则自动取消其余任务
async with asyncio.TaskGroup() as group:
    group.create_task(task_a())
    group.create_task(task_b())
    group.create_task(task_c())
```

共同点：并发执行、全部完成才继续、任一失败整体失败。**差异**：JS 的 `Promise.all` 在一个失败时**不会主动取消**其他还在跑的 Promise（它们继续跑，只是结果被忽略）；Python 的 `TaskGroup` 会**主动取消**剩余任务——这是它叫"结构化并发"的原因，资源管理更安全。如果要"等全部结束但不要 fail-fast"，JS 用 `Promise.allSettled`，Python 可给每个任务加异常捕获。

---

## 四、用 `stream_reply()` 看真实的多路流水（本课核心）

看 `conversation.py` 第 38–61 行的真实代码：

```python
async def stream_reply(self, text, trace):
    stream = self.session.reply_stream
    reply = stream.reply = RenderedReply(trace)
    held_video_frames = stream.held_video_frames
    sentences = asyncio.Queue(maxsize=2)
    pcm = asyncio.Queue(maxsize=4)

    async def synthesize():
        await self.providers.tts.synthesize_sentences(sentences, trace, on_chunk_async=pcm.put)
        await pcm.put(None)

    try:
        trace.mark("render.start")
        async with asyncio.TaskGroup() as group:
            group.create_task(self.providers.llm.queue_reply_sentences(text, trace, sentences))
            group.create_task(synthesize())
            group.create_task(reply.enqueue(resample_reply(pcm, self.settings.tts_sample_rate)))
            group.create_task(stream.play_to_end(reply))
        sent = {event["stage"] for event in trace.events}
        if not {"media.audio_first_frame", "media.video_first_frame"} <= sent:
            raise ProviderError("media_sender_inactive")
        trace.mark("media.end", held_video_frames=stream.held_video_frames - held_video_frames)
    finally:
        stream.stop_reply(reply)
```

`TaskGroup` 里同时跑了 **4 个任务**，它们靠两个队列串成一条流水线：

```
① queue_reply_sentences   LLM 生成文本，按标点分句，放进 sentences 队列
② synthesize              从 sentences 取句子，调 TTS 合成，放进 pcm 队列
③ reply.enqueue           从 pcm 取音频，配上口型画面，放进 reply
④ play_to_end             从 reply 取音频+画面，交给媒体轨播放
```

逐点理解：

- **四个任务并发**：不是等 LLM 全部生成完才合成，而是 LLM 生成一句、TTS 就合成一句、画面就配一句、播放就播一句——这正是"边生成边播报"低延迟的来源；
- **`sentences` / `pcm` 队列**是任务之间的传送带，`maxsize` 限制积压量（背压，第 5 点讲）；
- **`pcm.put(None)`** 是哨兵值，通知下游"音频到此结束"；
- **`async with TaskGroup`** 保证四个任务要么一起成功，要么一个失败全组取消；
- **`finally` 里 `stop_reply`** 无论成功失败都清理（第 7 课的 finally）。

**对照 JS**：这条流水线在 JS 里大致写成——用 `Promise.all` 并发跑几个 async 函数，中间用流或异步队列传数据：

```javascript
// JS：用流 + Promise.all 模拟流水线
const sentences = new AsyncQueue()
const pcm = new AsyncQueue()
await Promise.all([
  (async () => { for await (const s of llmStream()) sentences.push(s); sentences.close() })(),
  (async () => { for await (const s of sentences) pcm.push(await tts(s)); pcm.close() })(),
  (async () => { for await (const a of pcm) await play(a) })(),
])
```

Python 用 `TaskGroup` + `Queue` 把这套模式做成了标准库组件，写起来更规整、生命周期管理更安全。

---

## 五、队列：流水线上的传送带

`asyncio.Queue` 是任务之间传递数据的安全通道：

- `await queue.put(item)`：放入一个元素，队列满时等待；
- `item = await queue.get()`：取出一个元素，队列空时等待；
- `maxsize=2` 表示最多积压 2 个，放不进去就等——这就是**背压**，防止生产太快撑爆内存。

**对照 JS**：JS 没有内置 `asyncio.Queue`，但等价思路你用过——`ReadableStream`/`WritableStream` 的背压机制，或一个数组 + Promise 封装的异步队列。代码里 `await pcm.put(None)` 送结束信号，≈ JS 流里的 `controller.close()`。

| 概念 | Python | JavaScript |
| --- | --- | --- |
| 后台跑一个任务 | `asyncio.create_task(f())` | `const p = f()`（不 await） |
| 并发全部 | `asyncio.TaskGroup` | `Promise.all` / `Promise.allSettled` |
| 失败处理 | 一个失败自动取消全组 | 一个 reject 整体 reject（但不取消其他） |
| 取消 | `task.cancel()` | `AbortController.abort()` |
| 任务间传数据 | `asyncio.Queue` | `ReadableStream` / 自建异步队列 |
| 结束信号 | `queue.put(None)` | `controller.close()` |

**一句话差异**：JS 的 `Promise.all` 是"等结果"，Python 的 `TaskGroup` 是"管生命周期"——后者在任务失败时会主动取消其余任务，更适合管理连接、流这类需要收尾的资源。

---

## 六、动手任务

在 Python 交互环境里体验 TaskGroup 并发与自动等待：

```python
>>> import asyncio
>>> async def work(n):
...     await asyncio.sleep(1)
...     print(f"任务 {n} 完成")
...     return n
>>> async def main():
...     async with asyncio.TaskGroup() as tg:
...         t1 = tg.create_task(work(1))
...         t2 = tg.create_task(work(2))
...         t3 = tg.create_task(work(3))
...     print("全部完成:", [t1.result(), t2.result(), t3.result()])
>>> asyncio.run(main())   # 约 1 秒，三个任务并发
```

观察：三个各 1 秒的任务并发，总耗时约 1 秒（不是 3 秒），且"全部完成"在所有任务结束后才打印——这就是 TaskGroup 的自动等待。

再打开 `conversation.py` 第 38–61 行，对着上面的流水线，逐行说清 4 个任务各做什么、两个队列怎么串起来。

---

## 七、本课验收标准

- [ ] 能说出 `create_task` 与 JS 调用异步函数的区别（Python 协程惰性，需显式调度）；
- [ ] 能解释 `TaskGroup` 的两条性质（自动等待、失败即取消）；
- [ ] 能对照 JS `Promise.all` 说出 TaskGroup 的异同；
- [ ] 能画出 `stream_reply()` 里 4 任务 + 2 队列的流水线；
- [ ] 能解释 `maxsize` 背压和 `put(None)` 哨兵；
- [ ] 完成动手任务。

---

## 八、下一课预告

**第 11 课｜队列与流式流水线**：深入 `asyncio.Queue` 的生产者-消费者模型，用分句 TTS 流水线讲清"边生成边合成"的背压与结束信号处理。
