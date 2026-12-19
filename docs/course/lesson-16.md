# 第 16 课｜Session 与对话打断

> 目标：理解可持续连接中的多个语音轮次、状态与并发控制，掌握 Future、Event、Lock、Semaphore、shield 与取消清理。

## 一、与 JS/TS 的关键差异

| JS/TS | Python asyncio |
| --- | --- |
| Promise 可通过构造器的 resolve/reject 结算 | Future 由外部 set_result/set_exception 结算，等待者 await 它；已完成 Future 不能重复设置 |
| 单次通知或 EventTarget | asyncio.Event 是可重复 set/clear 的状态信号，已 set 时 wait 可立即返回 |
| JS 事件循环中 await 前后可能穿插其他回调 | asyncio 同样可在悬挂点交错，需要防止逻辑竞争 |
| JS 常用第三方异步 mutex/限流 | asyncio.Lock、Semaphore 提供协程同步 |
| AbortSignal 与共享 Promise | shield 防止等待者的取消传播给被保护的任务；等待者本身仍会被取消 |

```javascript
async function run() {
  let finish
  const result = new Promise(resolve => { finish = resolve })
  finish('ready')
  finish('again')
  console.log(await result)
}
run()
```

```python
import asyncio

async def main():
    future = asyncio.get_running_loop().create_future()
    future.set_result("ready")
    try:
        future.set_result("again")
    except asyncio.InvalidStateError:
        print("already completed")
    print(await future)

asyncio.run(main())
```

JS 输出 ready，Promise 后续 resolve 不改变状态。Python 输出 already completed、ready，因此异步回调设置 Future 前经常检查 done()，避免多次完成。

## 二、Session、Turn、Conversation 的职责

| 对象 | 生命周期与状态 |
| --- | --- |
| SessionManager | 活动会话、容量、租期、正在关闭的任务 |
| Session | 一条媒体连接，多轮语音、输入队列、播放及后台任务 |
| Turn | 一轮录音的 trace、音频队列或识别结果 Future、结束条件 |
| Conversation | 该轮固定的 turn 引用、识别、生成、播放和诊断 |

源码：[session_manager.py](../../services/studio/session/session_manager.py) 管理 _sessions、_leases、_closing。create() 在检查上限、创建、占用名额之间不 await，因此同一事件循环的其他协程不能在这些步骤中插入。这个约束不能扩展成多线程安全保证。

[turn.py](../../services/studio/session/turn.py) 中 Turn 对非流式识别创建容量 BUFFERED_FRAMES+1 的音频 Queue，并为终止信号预留位置；流式识别使用 Future 保存结果。end() 更新 recording、取消定时器，正常通知消费者结束。

[session.py](../../services/studio/session/session.py) 的 attach() 启动采集相关任务；[audio_input.py](../../services/studio/session/audio_input.py) 的 receive() 从 track.recv() 取得帧并重采样为 16kHz 单声道，依据模式交给 ASR 队列、自动开轮逻辑或当前录音。

## 三、从正常轮次到打断

```text
track.recv → AudioInput.receive
                ↓
       Turn / 持续 ASR 事件
                ↓
Session.open_turn → Conversation.process_turn
                ↓
recognize → LLM/TTS/Renderer → Playback → Trace.save
```

在持续识别模式中，Session.on_asr_segment() 检查事件序号、类别及当前状态。新段在适合打断旧回复时，interrupt_reply() 标记诊断、清空旧 playback、停止对应回复并取消旧 turn_task。open_turn() 创建新的 Turn、Conversation，并将 previous 传给 process_turn()。新轮可以接收识别结果，但生成回复前会等待旧轮结束；process_turn() 还核对 session 是否 closed、current_turn 是否仍为自己持有的 turn。

[conversation.py](../../services/studio/session/conversation.py) 的 process_turn 按取消、失败分类记录状态，finally 清理播放和保存 trace。这个顺序防止上一轮清理错误影响下一轮；阅读时关注共享资源仍由谁拥有，而不是只看一个 cancelled 布尔值。

## 四、有界预录音及协程同步

```python
from collections import deque

pre_roll = deque(maxlen=3)
for frame in range(1, 6):
    pre_roll.append(frame)
print(list(pre_roll))
```

输出 [3, 4, 5]。真实 Session.pre_roll(maxlen=9) 回填自动开轮前的短音频，避免因为触发检测丢失句首。

Event 可用于等待一次条件满足：

```python
import asyncio

async def main():
    done = asyncio.Event()

    async def play():
        print("start")
        await done.wait()
        print("finished")

    task = asyncio.create_task(play())
    await asyncio.sleep(0)
    done.set()
    await task

asyncio.run(main())
```

在 Studio 的 Playback 中 audio_done 表示播放结束，RenderedReply.rendered 表示渲染完成。Event 只通知状态，不传输如 Future 那样的一次结果。

Lock 与 Semaphore：Lock 用于互斥访问，Semaphore 控制同时进入的任务数。两者都适用于协程，跨线程需使用线程同步工具。

```python
import asyncio

async def main():
    lock = asyncio.Lock()
    limit = asyncio.Semaphore(2)
    active = 0
    peak = 0

    async def work():
        nonlocal active, peak
        async with limit:
            async with lock:
                active += 1
                peak = max(peak, active)
            try:
                await asyncio.sleep(0.01)
            finally:
                async with lock:
                    active -= 1

    await asyncio.gather(*(work() for _ in range(5)))
    print(peak, active)

asyncio.run(main())
```

输出 2 0。Semaphore 允许最多两个工作同时进入，Lock 保护统计更新。此例是独立练习；SessionManager 实际的同步 create 依靠同一循环内无 await 的原子步骤。

## 五、shield 与共享清理任务

```python
import asyncio

async def cleanup():
    await asyncio.sleep(0.02)
    print("released")

async def main():
    shared = asyncio.create_task(cleanup())

    async def wait_for_close():
        await asyncio.shield(shared)

    waiter = asyncio.create_task(wait_for_close())
    await asyncio.sleep(0)
    waiter.cancel()
    try:
        await waiter
    except asyncio.CancelledError:
        print("waiter cancelled")
    await shared
    print("shared done", shared.done())

asyncio.run(main())
```

输出 waiter cancelled、released、shared done True。若取消 shared 本身，shield 无法保护它。真实 SessionManager.close() 复用 _start_close() 保存的清理 Task，再 await asyncio.shield(task)。DELETE、断线、到期共享同一清理任务；取消某个等待者不应放弃尚未释放的连接名额。Conversation.recognize() 亦使用 shield 等待 turn.transcript。

## 六、实战与验收

- 用 fake 设计一个旧回复：旧任务 finally 记录释放，再创建新任务等待旧任务结束后打印 new reply。模拟正常切换和打断。
- 在上述示例预测去掉 shield 会产生怎样的取消传播，并实测。
- 从 Session.begin() 跟踪 HTTP 手动开始，从 Turn.end() 跟踪录音结束；对比 streaming ASR 的自动分轮。
- 阅读 test_session_manager.py 的 test 方法，选择与容量或 close 有关的测试验证。

- [ ] 能区分 Session、Turn、Conversation，画出正常与打断时序。
- [ ] 能解释 Future、Event、Lock、Semaphore、shield 的用途与 JS 差异。
- [ ] 能说明为什么旧轮清理完成后再进行新轮回复，并解释并发关闭的资源所有权。
- [ ] 已运行 fake 练习并检查状态和清理顺序。

下一课：providers 与流式模型调用。
