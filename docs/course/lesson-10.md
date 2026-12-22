# 第 10 课｜并发与任务编排

> 前置：第 09 课 async/await、事件循环。目标：能独立编排多个协程，预测任务的执行顺序，处理失败、取消与超时，并读懂 Studio 的回复调度。

## 一、Coroutine、Task、Future

- 调用 async def 得到 Coroutine，表示待执行的协程；漏掉 await、也没有调度时，函数体不会执行，通常还会出现未等待协程的警告。这和 JS 不同：调用 async 函数会立即执行函数体到首次 await 或结束，并返回一个 Promise；Python 只是创建协程对象，需要等待或调度才会运行。
- Task 由事件循环驱动协程，具备 done()、cancel()、result() 等接口。result() 应在任务完成后读取，可以通过 await 等待结果。恢复时机也有差别：JS 里即使 Promise 已经完成，后续代码仍通过微任务恢复；Python 直接 await 裸协程或已经完成的 Task，不保证发生切换。
- Future 表示未来由其他逻辑填入的结果，可由事件循环创建，再由生产者 set_result 或 set_exception。Task 是 Future 的子类，Task 的结果由协程产生，不能像普通 Future 那样手动 set_result。
- 创建的任务应有明确所有者并保留引用。使用 TaskGroup 可以让组负责保存和等待任务。

先看两段等价写法在调度时机上的差别。

```javascript
async function work() {
  console.log('B')
  await Promise.resolve()
  console.log('C')
}

async function main() {
  console.log('A')
  const task = work()
  console.log('D')
  await task
  console.log('E')
}
main()
```

```python
import asyncio

async def work():
    print("B")
    await asyncio.sleep(0)
    print("C")

async def main():
    print("A")
    task = asyncio.create_task(work())
    print("D")
    await task
    print("E")

asyncio.run(main())
```

JS 输出 A → B → D → C → E；Python 默认调度下输出 A → D → B → C → E。Python 的 create_task 只是安排执行，当前协程需要给事件循环机会；启用特殊的 eager task factory 时启动行为可能不同。

**示例：Future 在录音轮次中承载最终识别结果**（[services/studio/session/turn.py](../../services/studio/session/turn.py#L16-L28)）

```python
def __init__(self, session):
    self.trace = Trace(session, uuid.uuid4().hex)
    self.transcript = asyncio.get_running_loop().create_future()
    self.total = 0
    self.recording = True
    self.running = False
    self.timer = asyncio.get_running_loop().call_later(15, self.end, "duration_limit")
```

每个对话 Session 共用一个有界 Queue，持续传递多帧 PCM；每个 Turn 创建自己的 Future，等待 FunASR 的一次最终分段文本。`create_future()` 绑定当前运行的事件循环，它自身没有独立执行的协程。`call_later()` 返回定时器句柄，15 秒后调用 self.end("duration_limit")。计时从 FunASR 分段创建 Turn 时开始，收到终稿提前结束会取消句柄。recording 表示本轮仍在等待识别提交，running 表示对应的 Conversation 任务当前是否正在执行。

前端可以将 Future 类比成由外部 resolve 的 Promise，将 Session 音频队列类比成持续提供数据的 ReadableStream。追踪 `Session.on_asr_segment()`：收到 slice_type=2 时设置本轮 Future，`Conversation.recognize()` 通过 await 获得结果。想一想，下一轮讲话时，为什么需要新的 Future，却可以复用同一条音频队列和 WebSocket？

下面用短任务验证 gather 的返回顺序及异常行为。JS 的 Promise.all 接收的通常是已经启动的 Promise；Python 的 asyncio.gather 可以直接调度裸协程。

```python
import asyncio

async def work(name, delay):
    await asyncio.sleep(delay)
    return name

async def main():
    first = asyncio.create_task(work("A", 0.03))
    second = asyncio.create_task(work("B", 0.01))
    values = await asyncio.gather(first, second)
    print(values, first.done(), second.done())

asyncio.run(main())
```

输出 ['A', 'B'] True True。B 可能先完成，gather 的结果顺序仍与输入一致。若改为连续 await work("A", ...) 和 await work("B", ...)，等待时间将累加。

gather 和 Promise.all 的默认失败行为都不会自动取消兄弟任务，不过 Promise.all 通常只传播一个拒绝原因。下面让事件循环保持运行，观察 gather 失败后另一个任务仍可完成：

```python
import asyncio

async def sibling():
    await asyncio.sleep(0.02)
    print("sibling finished")

async def fail():
    raise ValueError("failed")

async def main():
    task = asyncio.create_task(sibling())
    try:
        await asyncio.gather(task, fail())
    except ValueError:
        print("gather failed")
    await task

asyncio.run(main())
```

输出 gather failed、sibling finished。gather(return_exceptions=True) 则把异常作为对应位置的结果返回；调用方需要逐项检查。若 gather 本身被取消，它会尝试取消尚未完成的子项。

## 二、TaskGroup 的作用域

**示例：任务组把四个业务环节放到同一生命周期**（[services/studio/session/conversation.py](../../services/studio/session/conversation.py#L42-L72)）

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

`sentences` 和 `pcm` 是有界队列，分别连接文本分句、TTS 及音频重采样。内部协程 `synthesize()` 为正常完成的 PCM 流写入 None。TaskGroup 同时调度 LLM、合成、入队和播放四个协程，正常退出需要全部完成，任一任务以非取消异常失败时会取消其余任务并等待清理；这点和 Promise.all 不同，后者失败时不会自动取消其他操作。finally 无论成功或失败都会停止当前 reply；退出任务组后再检查是否实际发送过音视频帧。

读这段代码时，可以想想：假设第 52 行的 LLM 请求失败，TTS 此时还在等待 `sentences.get()`，它如何退出？为什么不能只等待最后一个播放任务？

正常退出组时，所有子任务都已完成，可以读取结果。组内任一子任务抛出非取消异常，组会请求取消仍在运行的兄弟任务、等待其清理，然后传播异常。单个子任务自身被取消不一定取消整个组。相较于 gather，TaskGroup 提供的是任务生命周期约束。

四项任务对应的实际数据流如下。

```text
LLM.queue_reply_sentences
   ↓ sentences 队列（2）
TTS.synthesize_sentences
   ↓ pcm 队列（4）
resample_reply → RenderedReply.enqueue
   ↓ reply.pcm
持续运行的 Renderer 流 → ReplyStream.accept → 共享音画时隙
   ↓
StudioTrack.recv / play_to_end 等待播放结束
```

### 失败、取消和异常组

```python
import asyncio

async def worker():
    try:
        await asyncio.sleep(10)
    finally:
        print("worker cleaned")

async def fail():
    await asyncio.sleep(0)
    raise ValueError("provider failed")

async def main():
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(worker())
            group.create_task(fail())
    except* ValueError as errors:
        print(type(errors).__name__, len(errors.exceptions))

asyncio.run(main())
```

预期先输出 worker cleaned，再输出 ExceptionGroup 1。ExceptionGroup 可包含多个异常，except* ValueError 筛选其中相符的部分，其余异常仍可继续传播。普通 except ValueError 不会拆开异常组。JS 的 Promise.all 通常只传播一个拒绝原因，Python 的 TaskGroup 则可能把多个失败放进 ExceptionGroup，交给 except* 分别处理。

CancelledError 继承 BaseException，except Exception 捕获不到它。任务被取消时通常在 await 处感受到取消；需要清理时使用 finally，若显式捕获 CancelledError，清理后通常应重新抛出。类似 JS 的 AbortController，Task.cancel() 也是一种请求：它在协程的 await 处抛出 CancelledError，需要被执行逻辑配合，因此同步阻塞函数或线程内工作未必马上停止。

## 三、外部取消和超时

**示例：会话级 FunASR 在关闭输入时才启动 3 秒截止时间**（[asr_client.py](../../services/studio/providers/asr_client.py#L54-L93)）

```python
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
```

`timeout(None)` 创建尚无截止时间的异步超时作用域，允许整个会话持续收音。TaskGroup 启动 send() 协程，父任务同时接收识别事件；每轮语句的最终分段由 on_segment 回调交付，WebSocket 继续运行。

会话音频队列读到 None 后，send() 发完残留 PCM，置位 stopping，使用事件循环的单调时间设置 3 秒截止时间，然后发送 ASR_END。只有 stopping 已置位且收到 is_final=true 时，接收侧才正常 return。提前关闭或模型错误会使异常离开 TaskGroup，触发发送任务取消并等待清理；超时或外部取消也通过这些上下文退出并关闭 WebSocket。

与 JS 的 WebSocket message 回调和 AbortController 配合 setTimeout 类似，这里用外层 timeout、Event 和 TaskGroup 显式组织发送、接收与关闭。每轮 15 秒计时器属于 Turn，ASR 关闭输入后的 3 秒截止时间属于整个会话的识别任务。二者分别控制语句时长和连接收尾。

下面短脚本用于观察取消和超时的输出。JS 里 Promise.race 可以让等待提前返回，但底层操作可能继续运行；Python 的 wait_for 默认会取消被等待的任务，并等待取消处理完成。

```python
import asyncio

async def work():
    try:
        await asyncio.sleep(10)
    finally:
        print("cleanup")

async def main():
    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        print("cancelled")

    try:
        await asyncio.wait_for(work(), timeout=0.01)
    except TimeoutError:
        print("timeout")

asyncio.run(main())
```

输出 cleanup、cancelled、cleanup、timeout。wait_for 会等待取消处理，实际等待可能超过 timeout。若希望一个共享任务在等待者取消后仍执行，可以使用 shield，详见第 16 课。

## 四、动手与总验收

用独立脚本模拟 LLM、TTS、播放三个任务，分别完成：

1. 使用 dataclass 保存模拟配置和每个任务延迟，再用一个类保存任务结果（复用前 9 课）。
2. 正常完成：预测打印顺序、测量总耗时。
3. 让 TTS 抛 ValueError：观察 gather 与 TaskGroup 差异。观察 gather 时保持外层循环继续运行，避免 asyncio.run 退出清理掩盖正常语义。
4. 从外部取消整个 TaskGroup 的父任务，验证所有已启动子任务进入 finally。
5. 为任务设置超时，解释等待超时与真正停止的边界。

- [ ] 能预测 JS/Python 的 async 调用与调度顺序，并区分 Coroutine、Task、Future。
- [ ] 能独立使用 gather、TaskGroup，处理取消、ExceptionGroup、except* 和超时。
- [ ] 能说清楚 Studio 回复流水的四个任务、FunASR 发送和接收协程的职责及异常清理路径。
- [ ] 能解释为什么每轮使用新的 Future，而会话级 ASR 在句尾后继续运行；区分 Turn 的 15 秒和 ASR 关闭输入后的 3 秒。
- [x] 课堂已运行综合练习的修正版，预测与实测见下表。独立编程验收另计。

## 五、课堂总结与实测记录

**进度（2026-12-22）**　已完成讲解和分步练习，待独立编写第六节的 `main()`。复习简写见 [Python 语法糖与 JS 对照](js-python-cheatsheet.md#python-sugar)。

| 掌握情况 | 课堂表现与复习重点 |
| --- | --- |
| 已理解 | 能解释每轮为什么要新建 Future，能预测超时后的清理耗时和任务最终状态 |
| 基本理解 | 能区分回复任务组内外的异常类型。复习时再口述四个任务如何衔接，以及句尾和会话关闭的区别 |
| 需要巩固 | 预测默认调度顺序，区分 gather 与 TaskGroup 失败后的行为，独立写出创建任务、等待取消和超时捕获代码 |

### 读并发代码时，先问三个问题

1. **谁在运行？** `work()` 创建协程对象。直接 `await work()` 在当前任务中执行。要独立调度，写 `group.create_task(self.work("LLM", 3))`，把业务参数交给 `work`。默认调度下，先创建 A、B 再 `await b`，不会让 B 插队。
2. **谁在等什么？** `gather(a, b)` 按传入顺序返回结果。任务内部的 `results.append(name)` 按执行到该行的顺序记录。一个任务失败，已经追加的内容仍保留。Studio 每个 Turn 用新的 Future 等一次终稿，Session 的 WebSocket 可以连续接收多轮消息。
3. **谁负责收尾？** `task.cancel()` 发出请求，`await task` 等待结束。协程捕获取消后返回 100，状态为 `done=True, cancelled=False`。清理后用裸 `raise` 重新抛出取消，最终两个状态均为 True。

| 场景 | 外层看到的结果 |
| --- | --- |
| `gather` 中 TTS 抛出 `ValueError` | 默认立即传播该异常，其他任务可继续运行 |
| `TaskGroup` 中 TTS 抛出 `ValueError` | 请求取消未完成的兄弟任务，等待清理后抛出 `ExceptionGroup`，用 `except* ValueError as e` 匹配，遍历 `e.exceptions` |
| 任务组正常退出后，首帧检查失败 | 直接抛出 `ProviderError`。无论组内任务失败还是组外检查失败，Studio 都会执行外层 `finally` 中的 `stream.stop_reply(reply)` |
| 外部取消任务组的父任务，清理成功 | 等待父任务的调用方收到 `asyncio.CancelledError`，普通 `except Exception` 捕获不到它 |
| `asyncio.timeout` 自己的截止时间到达，取消正常传播 | 在 `async with` 外捕获 `TimeoutError`。课堂示例第 2.002 秒开始清理，第 5.006 秒才捕获超时 |

**两个计时器**　Turn 创建时启动 15 秒计时，收到终稿后取消，超时仍无终稿则用空文本解除等待。LLM 和播放时间不计入。会话音频队列读到 `None`、发完剩余 PCM 后，才设置 3 秒截止时间并发送 `ASR_END`。说完一句话或沉默 30 秒都不会启动这个倒计时。

### 分步练习的预测与实测

三个独立模拟任务的延迟依次为 LLM 3 秒、TTS 2 秒、PLAY 1 秒。只有成功的任务才追加名称。以下为本机课堂运行记录，耗时仅供对照。

| 实验 | 课堂预测或作答 | 修正版实测 |
| --- | --- | --- |
| 正常并发 | 提交了任务组写法，未预测顺序 | 3.002 秒，完成顺序 PLAY → TTS → LLM，按变量读取结果仍可按 LLM → TTS → PLAY 打印 |
| TTS 失败，TaskGroup | 空列表，LLM 完成，3 秒 | 2.002 秒，只有 PLAY 成功，LLM 被取消 |
| TTS 失败，gather | 三项结果，2 秒 | 2.002 秒捕获异常，3.002 秒 LLM 完成。异常处理后额外等待 2 秒，4.003 秒结束，结果为 PLAY、LLM |
| 0.5 秒后取消父任务 | 调用了 `cancel()`，漏掉 `await task` | 三个已启动子任务全部清理后，外层捕获取消，结果为空 |
| 1.5 秒超时 | PLAY 成功，LLM、TTS 取消，捕获 `TimeoutError` | 预测正确。`wait_for` 和 `timeout` 均约 1.501 秒结束 |

<a id="final-check"></a>
## 六、独立编程验收（待完成）

使用 Python 3.11+。下列函数模拟三个独立操作，保留函数定义，独立补全 `main()`。

```python
import asyncio

async def llm():
    await asyncio.sleep(1)
    return "你好"

async def tts():
    await asyncio.sleep(2)
    return "语音数据"

async def render():
    await asyncio.sleep(3)
    return "视频数据"

async def main():
    # 在这里完成验收题
    pass

asyncio.run(main())
```

- [ ] 用 `TaskGroup` 并发启动三个任务，保存任务引用。
- [ ] 用 `asyncio.timeout(5)` 限制整个任务组的运行时间。
- [ ] 全部成功后按 LLM、TTS、渲染顺序打印三个返回值。
- [ ] 超时时打印“执行超时”，避免读取未完成或已取消任务的结果。
- [ ] 用 `finally` 保证成功、超时或其他异常时都打印一次“释放资源”。

先预测，再运行。用 5 秒验证成功路径，再仅将超时改为 1.5 秒验证超时路径。记录两次输出和耗时，解释为什么在超时作用域外捕获异常。完成独立作答和核对后再更新课程进度。

下一课：[异步生成器与流式流水线](lesson-11.md)。
