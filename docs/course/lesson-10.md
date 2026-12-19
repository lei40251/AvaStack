# 第 10 课｜并发与任务编排

> 前置：第 09 课 async/await、事件循环。目标：能独立编排多个协程，预测任务的执行顺序，处理失败、取消与超时，并读懂 Studio 的回复调度。

## 一、与 JS/TS 的关键差异

| 主题 | JavaScript | Python |
| --- | --- | --- |
| 调用 async 函数 | 立即执行函数体至首次 await 或结束，返回 Promise | 创建协程对象，等待执行或调度 |
| await | 即使 Promise 已完成，后续代码也通过微任务恢复 | 直接 await 裸协程或已完成 Task 不保证切换 |
| 并发等待 | Promise.all 接收通常已启动的 Promise | asyncio.gather 可以自动调度裸协程 |
| 结构化并发 | Promise.all 的失败不会自动取消其他操作 | TaskGroup 对非取消异常请求取消其余任务并等待清理 |
| 取消 | 通常通过 AbortController 发信号，操作必须支持 | Task.cancel() 请求在协程中抛出 CancelledError |
| 超时 | Promise.race 可提前返回，底层操作可能继续 | wait_for 默认取消被等待任务，并等待取消处理 |
| 异常 | Promise.all 通常传播一个拒绝原因 | TaskGroup 可传播 ExceptionGroup |

先预测两段程序的输出。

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

JS 输出 A → B → D → C → E；Python 默认调度下输出 A → D → B → C → E。Python 的 create_task 安排执行，当前协程需要给事件循环机会；启用特殊的 eager task factory 时启动行为可能不同。

## 二、Coroutine、Task、Future

- 调用 async def 得到 Coroutine，表示待执行的协程；漏掉 await、也没有调度时，函数体不会执行，通常还会出现未等待协程的警告。
- Task 由事件循环驱动协程，具备 done()、cancel()、result() 等接口。result() 应在任务完成后读取，可以通过 await 等待结果。
- Future 表示未来由其他逻辑填入的结果，可由事件循环创建，再由生产者 set_result 或 set_exception。Task 是 Future 的子类，Task 的结果由协程产生，不能像普通 Future 那样手动 set_result。
- 创建的任务应有明确所有者并保留引用。使用 TaskGroup 可以让组负责保存和等待任务。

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

gather 和 Promise.all 的默认失败行为都不会自动取消兄弟任务。下面让事件循环保持运行，观察 gather 失败后另一个任务仍可完成：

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

输出 gather failed、sibling finished。gather(return_exceptions=True) 则把异常作为对应位置的结果返回；调用方必须逐项检查。若 gather 本身被取消，它会尝试取消尚未完成的子项。

## 三、TaskGroup 的作用域

```python
import asyncio

async def work(name, delay):
    await asyncio.sleep(delay)
    return name

async def main():
    async with asyncio.TaskGroup() as group:
        a = group.create_task(work("LLM", 0.02))
        b = group.create_task(work("TTS", 0.01))
    print(a.result(), b.result())

asyncio.run(main())
```

正常退出组时，所有子任务都已完成，可以读取结果。组内任一子任务抛出非取消异常，组会请求取消仍在运行的兄弟任务、等待其清理，然后传播异常。单个子任务自身被取消不一定取消整个组。相较于 gather，TaskGroup 提供的是任务生命周期约束。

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

预期先输出 worker cleaned，再输出 ExceptionGroup 1。ExceptionGroup 可包含多个异常，except* ValueError 筛选其中相符的部分，其余异常仍可继续传播。普通 except ValueError 不会拆开异常组。

CancelledError 继承 BaseException，except Exception 捕获不到它。任务被取消时通常在 await 处感受到取消；需要清理时使用 finally，若显式捕获 CancelledError，清理后通常应重新抛出。类似 JS AbortSignal，这种取消需要被执行逻辑配合，因此同步阻塞函数或线程内工作未必马上停止。

## 四、外部取消和超时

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

## 五、读 Studio 源码

打开 [conversation.py](../../services/studio/session/conversation.py)，找到 Conversation.stream_reply()。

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

该方法创建两个有界队列、本轮 RenderedReply 和内部 synthesize 协程。

```python
async with asyncio.TaskGroup() as group:
    group.create_task(self.providers.llm.queue_reply_sentences(text, trace, sentences))
    group.create_task(synthesize())
    group.create_task(reply.enqueue(resample_reply(pcm, self.settings.tts_sample_rate)))
    group.create_task(stream.play_to_end(reply))
```

四个任务分别生产分句、合成 PCM、重采样并排入回复缓冲、等待渲染和播放结束。实际渲染流由会话持有，第四项负责等待播放结束。句子、PCM 可以分批到达，第 11 课将深入队列。退出组后检查音视频首帧标记；finally 调用 stop_reply(reply) 清理对应回复。

继续阅读 process_turn()，找出 asyncio.timeout(150)、CancelledError 分支、异常分支和 trace 保存。体会组内失败传播到整轮状态的路径。

## 六、动手与总验收

用独立脚本模拟 LLM、TTS、播放三个任务，分别完成：

1. 使用 dataclass 保存模拟配置和每个任务延迟，再用一个类保存任务结果（复用前 9 课）。
2. 正常完成：预测打印顺序、测量总耗时。
3. 让 TTS 抛 ValueError：观察 gather 与 TaskGroup 差异。观察 gather 时保持外层循环继续运行，避免 asyncio.run 退出清理掩盖正常语义。
4. 从外部取消整个 TaskGroup 的父任务，验证所有已启动子任务进入 finally。
5. 为任务设置超时，解释等待超时与真正停止的边界。

- [ ] 能预测 JS/Python 的 async 调用与调度顺序，并区分 Coroutine、Task、Future。
- [ ] 能独立使用 gather、TaskGroup，处理取消、ExceptionGroup、except* 和超时。
- [ ] 能说清楚 Studio 四个任务的职责及异常清理路径。
- [ ] 已运行综合练习，并记录预测和实测结果。

下一课：异步生成器与流式流水线。
