# 第 10 课｜并发与任务编排

> 本课目标：区分协程对象、Task 与 Future，理解 Studio 并发任务的启动、等待、失败和取消。
> 编写依据：`README.md` 第 64 行与"每课怎么上"、`COURSE-PLAN.md` 第 134–140 行与第 271–297 行（第 10–22 课必用的差异优先要求）。已熟悉的 JS 概念简要回顾，重点讲行为差异与 Python 独有机制。

---

## 一、回顾上一课

第 9 课学了 `async def`、`await`、事件循环，与 JS 的 async 模型对照过——基础概念几乎一样。这节课解决下一个问题：**多个协程如何同时运行、如何协同、失败或取消时如何收尾**。

Studio 的一轮回复要并发做四件事：LLM 生成分句、TTS 合成语音、渲染配口型、播放媒体。它们跑在 `Conversation.stream_reply()` 的一个 `TaskGroup` 里。

---

## 二、协程对象、Task 与 Future（简要回顾）

JS 只有一个 Promise，Python 分三层，这是理解本课差异的基础：

| 概念 | 含义 | JS 近似对应 |
| --- | --- | --- |
| 协程对象 coroutine | 调用 `async def` 函数得到的对象，**不会执行** | 无直接对应（JS 调用即执行） |
| Task | 被事件循环调度的协程，有状态、可取消 | Promise |
| Future | 更底层的结果占位符，Task 是它的子类 | Promise（更接近） |

`asyncio.create_task(coro)` 把协程包装成 Task 并调度；`gather(a(), b())` 并发等全部完成（≈ `Promise.all`）；`wait_for(coro, n)` 加超时。这些基础对照已在第 9 课建立，本课重点看它们**行为不同的地方**。

---

## 三、TaskGroup：结构化并发

Studio 用的是 `TaskGroup` 而非裸 `create_task`：

```python
async with asyncio.TaskGroup() as group:
    group.create_task(task_a())
    group.create_task(task_b())
    group.create_task(task_c())
# 离开 with 时，所有任务完成才继续
```

- **自动等待**：离开 `async with` 块时等所有组内任务完成；
- **失败即取消**：任一任务抛异常，其余任务被自动取消，异常统一抛出；
- 多个任务同时失败时抛 `ExceptionGroup`（Python 3.11+），可用 `except*` 选择性捕获：

```python
try:
    async with asyncio.TaskGroup() as group:
        ...
except* ValueError as eg:
    ...
except* ProviderError as eg:
    ...
```

取消任务时抛 `asyncio.CancelledError`。**它继承自 `BaseException` 而非 `Exception`**——`except Exception` 捕获不到它，要捕获取消必须显式写 `except asyncio.CancelledError`。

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

`TaskGroup` 里 4 个任务靠 2 个队列串成流水线：

```
① queue_reply_sentences   LLM 生成文本，按标点分句，放进 sentences 队列
② synthesize              从 sentences 取句子，调 TTS 合成，放进 pcm 队列
③ reply.enqueue           从 pcm 取音频，配上口型画面，放进 reply
④ play_to_end             从 reply 取音频+画面，交给媒体轨播放
```

四个任务并发：LLM 生成一句、TTS 就合成一句、画面配一句、播放一句——这是"边生成边播报"低延迟的来源。`pcm.put(None)` 是哨兵值通知下游结束。`finally` 里 `stop_reply` 无论成功、失败还是取消都清理。

---

## 五、与 JS/TS 的关键差异

> 每项并列展示 JS/TS 与 Python 代码、预期输出、触发条件与原因，并回答四问：JS 原有思维是什么？Python 会发生什么？为什么？在 Studio 中误用会造成什么后果？

### 差异 1：调用 async 函数是否立即执行

**JS 原有写法**：调用即执行，返回已开始运行的 Promise。

```javascript
const p = taskA()   // 这一行 taskA 就开始执行了
```

**Python 写法与输出**：

```python
coro = task_a()
print("after call")              # 输出: after call（task_a 内部没打印）
asyncio.create_task(coro)        # 到这才开始调度
```

```
实际输出：
after call
task_a 开始执行   ← 只出现在 create_task 之后
```

**为什么**：Python 协程对象是惰性的，必须交给事件循环调度；直接调用只构造对象。未调度的协程触发 `RuntimeWarning: coroutine was never awaited`。

**Studio 误用后果**：若把 `group.create_task(self.providers.llm.queue_reply_sentences(...))` 误写成直接调用，LLM 分句根本不运行，`sentences` 队列空着，TTS 无输入，用户**听到静音、看不到字幕**，日志出现未等待协程告警。

### 差异 2：Promise.all 与 TaskGroup 的失败/取消语义

**JS 原有写法**：一个 reject 整体失败，但其他 Promise 继续在后台跑。

```javascript
await Promise.all([failTask(), longTask()])
// failTask reject 后，longTask 仍在后台运行
```

**Python 写法与输出**：

```python
async with asyncio.TaskGroup() as group:
    group.create_task(fail_task())   # 抛 ValueError
    group.create_task(long_task())   # 被自动取消
```

```
预期输出（long_task 内 finally 会执行）：
long_task 收到 CancelledError
异常：ExceptionGroup: unhandled errors (1 sub-exception)
```

**为什么**：TaskGroup 是结构化并发，任务生命周期绑定在 `async with` 块上，一个失败会取消全组再统一抛异常组。

**Studio 误用后果**：若照搬 JS"失败任务不影响其他任务"的经验，会忽略清理。在 `stream_reply()` 里一个任务失败时其余三个被取消，若没有 `finally: stream.stop_reply(reply)`，渲染流与媒体轨不释放，用户**播放卡住、会话资源泄漏**。

### 差异 3：CancelledError 不是 Exception

**JS 原有写法**：`catch (e)` 捕获所有错误；abort 表现为普通 rejection。

```javascript
try { await p } catch (e) { /* 捕获所有 */ }
```

**Python 写法与输出**：

```python
try:
    await cancelled_task
except Exception:
    print("catch Exception")            # 不会执行
except asyncio.CancelledError:
    print("catch CancelledError")       # 输出这一行
```

```
实际输出：
catch CancelledError
```

**为什么**：`asyncio.CancelledError` 继承自 `BaseException`（与 `KeyboardInterrupt`、`SystemExit` 同级），避免被宽泛的 `except Exception` 意外吞掉，保证取消能传播到任务边界。

**Studio 误用后果**：若清理代码写 `except Exception` 想兜住所有失败，外部取消（用户断线、打断回复）时清理被跳过，导致**旧回复的渲染任务残留、新旧音频混播**。正确做法是在 `finally` 清理，或显式捕获 `CancelledError`。

### 差异 4：多个失败的异常组与选择性捕获

**JS 原有写法**：`Promise.allSettled([...])` 返回结果/原因数组，自己遍历处理。

```javascript
const results = await Promise.allSettled([a(), b()])
results.forEach(r => { if (r.status === "rejected") handle(r.reason) })
```

**Python 写法与输出**：

```python
try:
    async with asyncio.TaskGroup() as group:
        group.create_task(raise_value_error())
        group.create_task(raise_type_error())
except* ValueError as eg:
    print("ValueError 组:", len(eg.exceptions))
except* TypeError as eg:
    print("TypeError 组:", len(eg.exceptions))
```

```
实际输出：
ValueError 组: 1
TypeError 组: 1
```

**为什么**：结构化并发下多个任务可同时失败，普通 `except` 无法表达"按类型分别处理一组异常"，Python 3.11 引入 `ExceptionGroup` 与 `except*` 解决。

**Studio 误用后果**：`stream_reply()` 里四个任务可能同时失败（LLM 超时 + TTS 断连）。用普通 `except Exception` 只能拿到笼统异常，无法区分哪个服务失败，诊断 trace **无法定位失败阶段**，排查弱网或故障失去依据。

### 差异 5：超时是否取消原任务

**JS 原有写法**：`Promise.race([p, timeout(n)])` 超时后 race 返回，但原 Promise 仍在跑（除非手动 abort）。

```javascript
await Promise.race([fetchData(), timeout(5)])
// 超时后 fetchData 仍在后台继续
```

**Python 写法与输出**：

```python
try:
    await asyncio.wait_for(long_task(), timeout=1)
except TimeoutError:
    print("超时，任务已被取消")
```

```
实际输出：
long_task 收到 CancelledError   ← wait_for 内部取消了它
超时，任务已被取消
```

**为什么**：`wait_for` 在超时时取消被包装的任务，避免后台残留。

**Studio 误用后果**：若照搬 `Promise.race` 经验认为"超时后原任务还在跑、丢弃结果即可"，会忽略取消带来的清理。模型调用超时后任务未正确取消和清理，**HTTP 连接池连接与 TTS 缓存会累积**，影响后续会话。

---

## 六、差异辨析与输出预测练习

> 按要求：先独立作答，再运行验证；发现的误区补入本课与速查表。

**题目**：预测下面代码的输出，并说明原因。

```python
import asyncio

async def worker(n):
    try:
        await asyncio.sleep(10)
        print(f"worker {n} done")
    except asyncio.CancelledError:
        print(f"worker {n} cancelled")
        raise
    finally:
        print(f"worker {n} finally")

async def main():
    async with asyncio.TaskGroup() as group:
        group.create_task(worker(1))
        group.create_task(worker(2))

asyncio.run(main())
```

请在三个条件下分别作答：

1. 正常等待 10 秒完成；
2. 其中一个 worker 在第 1 秒抛 `ValueError`；
3. 外部对任务调用 `cancel()`。

作答要点：哪个任务被取消？`CancelledError` 在哪一层被捕获？`finally` 何时执行？异常组在哪传播？

**先把你的答案发给我**，我再带你运行验证，并把误区补进本课和速查表。

---

## 七、动手任务

用模拟 LLM、TTS、播放任务复习前 9 课知识（类、async def、队列、TaskGroup），再分别模拟正常完成、一个任务失败、外部取消，观察各任务的 `finally`：

```python
import asyncio

class FakeTTS:
    async def synthesize(self, sentences, pcm):
        async for sentence in sentences:
            await asyncio.sleep(0.1)
            await pcm.put(sentence.encode())
        await pcm.put(None)

async def fake_llm(sentences, mode="ok"):
    for s in ["第一句", "第二句"]:
        if mode == "fail" and s == "第二句":
            raise ValueError("LLM 失败")
        await sentences.put(s)
    await sentences.put(None)

async def main(mode="ok"):
    sentences = asyncio.Queue(maxsize=2)
    pcm = asyncio.Queue(maxsize=4)
    tts = FakeTTS()
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(fake_llm(sentences, mode))
            group.create_task(tts.synthesize(sentences, pcm))
        print(f"[{mode}] 全部完成")
    except* ValueError:
        print(f"[{mode}] 捕获到 ValueError 异常组")
    finally:
        print(f"[{mode}] 清理：关闭流")

asyncio.run(main("ok"))
asyncio.run(main("fail"))
```

对照 `stream_reply()` 的 `finally: stream.stop_reply(reply)`，理解三种情况下资源何时释放。

---

## 八、本课验收标准

- [ ] 能说出协程对象、Task、Future 的区别及 JS 的近似对应；
- [ ] 能独立写出 `create_task` + `TaskGroup` 并发示例；
- [ ] 能解释哪个任务被取消、异常组在哪里传播、资源何时释放；
- [ ] 能复述「与 JS/TS 的关键差异」5 项及 Studio 误用后果；
- [ ] 完成第六节差异辨析（先作答再验证）与第七节动手任务。

**验收结果记录**（授课后填写）：

| 项目 | 结果 | 备注 |
| --- | --- | --- |
| 差异辨析题作答 | 待填写 | |
| 运行结果验证 | 待填写 | |
| 动手任务三种情况 | 待填写 | |
| 发现的误区（同步到速查表） | 待填写 | |

---

## 九、下一课预告

**第 11 课｜异步生成器与流式流水线**：对照 JS 的 generator / async iterator，学习 Python 的迭代协议、生成器、`async for`、`asyncio.Queue` 与背压，深入 `stream_reply()` 的两个队列。
