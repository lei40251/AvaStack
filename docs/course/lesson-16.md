# 第 16 课｜Session 与对话打断

> 目标：理解可持续连接中的多个语音轮次、状态与并发控制，掌握 Future、Event、Lock、Semaphore、shield 与取消清理。

## 一、Session、Turn、Conversation 的职责

| 对象 | 生命周期与状态 |
| --- | --- |
| SessionManager | 活动会话、容量、租期、正在关闭的任务 |
| Session | 一条媒体连接，多轮语音、输入队列、播放及后台任务 |
| Turn | 一个 FunASR 语音分段的 trace、识别结果 Future、15 秒结束定时器 |
| Conversation | 该轮固定的 turn 引用、识别、生成、播放和诊断 |

源码：[session_manager.py](../../services/studio/session/session_manager.py) 管理 _sessions、_leases、_closing。create() 在检查上限、创建、占用名额之间不 await，因此同一事件循环的其他协程不能在这些步骤中插入。这个约束不能扩展成多线程安全保证。JS 事件循环里 await 前后也可能穿插其他回调，asyncio 同样会在悬挂点交错，所以这里要用"不 await"的原子步骤防止逻辑竞争。

[turn.py](../../services/studio/session/turn.py) 中 Turn 使用 Future 保存结果，AudioInput 创建容量 BUFFERED_FRAMES+1 的会话级 Queue，并为 EOF 预留位置。Turn.end() 更新 recording 并取消定时器，尚未拿到终稿时以空文本解除等待。AudioInput.end_asr_input() 则结束整条会话音频输入。

[session.py](../../services/studio/session/session.py) 的 attach() 启动采集相关任务；[audio_input.py](../../services/studio/session/audio_input.py) 的 receive() 从 track.recv() 取得帧并重采样为 16kHz 单声道，对话音频经过回声过滤后进入 ASR 队列，直驱音频送入 Renderer。

## 二、从正常轮次到打断

```text
WebRTC / SIP 音频轨
    ↓
AudioInput.receive → 重采样 / 回声过滤 → 会话级 ASR 音频队列
    ↓
ASRClient.stream_recognize 持续收发 WebSocket
    ↓
Session.on_asr_segment
    ├── 新 index + 非空文本：open_turn，创建 Turn 和 Conversation
    ├── slice_type 0 / 1：更新识别预览
    └── slice_type 2：set_result(text)，结束本轮
                ↓
Conversation.recognize → LLM / TTS / Renderer → Trace.save
```

一个 Session 的 FunASR 连接从音频轨接入持续到音频输入关闭。每个新语音分段以 index 标识；每个 Turn 都有独立的 Future。直驱模式的 AudioInput 走 receive_direct()，不创建 ASR 音频队列或识别任务。

与前端 WebSocket 的 onmessage 回调类似，Session.on_asr_segment() 是同步事件处理方法；它在当前事件循环中检查分段编号、非空文本及当前状态，然后安排异步处理。新段在旧轮 processing 或 playing 时可以触发 interrupt_reply()，清空旧 playback、停止对应回复并取消旧 turn_task。open_turn() 创建新的 Turn、Conversation，并将 previous 传给 process_turn()。新轮可以接收识别结果，生成回复前等待旧轮结束；process_turn() 还核对 session 是否 closed、current_turn 是否仍为自己持有的 turn。

**示例：FunASR 分段何时开轮、何时提交结果**（[services/studio/session/session.py](../../services/studio/session/session.py#L111-L158)）

```python
def on_asr_segment(self, event):
    if self.closed or self.capture_ended:
        return
    index = event.get("index")
    kind = event.get("slice_type")
    text = (event.get("text") or "").strip()
    if type(index) is not int or index < self.asr_segment or kind not in (0, 1, 2) or not text:
        return
    if index > self.asr_segment:
        self.asr_segment = index
        if self.busy and self.current_turn.recording:
            self.asr_turn = None
            return
        previous = self.turn_task if self.busy else None
        if previous is not None and self.current_turn.trace.status in ("processing", "playing"):
            self.interrupt_reply(index)
        self.asr_turn = self.open_turn(previous=previous)
        self.asr_turn.trace.mark("asr.start", segment=index)
        self.asr_turn.trace.mark("asr.first_text")
    turn = self.asr_turn
    if turn is None or not turn.recording:
        return
    if kind != 2:
        turn.trace.asr_preview = (turn.trace.asr_preview + text)[-500:]
        return
    start, end = event.get("start_time"), event.get("end_time")
    # 没有在线预览的极短分段可能沿用上一段的 start_time。
    if turn.trace.asr_preview and type(start) is int and type(end) is int and 0 <= start <= end:
        turn.total = (end - start) * 32
    if turn.total > INPUT_LIMIT:
        turn.end("duration_limit")
        return
    turn.trace.asr_preview = text[-500:]
    turn.transcript.set_result(text)
    turn.end("vad_silence")
```

开轮和提交是两个时机。收到新 index 时建立轮次；若上一轮仍在等待终稿，则忽略该新分段。在线预览只更新字幕，最终分段才通过 set_result 解除 Conversation 的等待。16 kHz、单声道、16 位的 PCM 每毫秒 32 字节，可用时间戳时以此换算分段长度；缺少可靠时间戳时 total 可能仍为 0。重复最终事件会被 recording 状态挡下，旧 index 也会被忽略。

[conversation.py](../../services/studio/session/conversation.py) 的 process_turn 按取消、失败分类记录状态，finally 清理播放和保存 trace。这个顺序防止上一轮清理错误影响下一轮；阅读时关注共享资源仍由谁拥有，而不是只看一个 cancelled 布尔值。

**示例：打断一轮回复的实际动作**（[services/studio/session/session.py](../../services/studio/session/session.py#L161-L168)）

```python
def interrupt_reply(self, segment):
    self.current_turn.trace.mark("reply.interrupted", segment=segment)
    self.playback = None
    if self.reply_stream is not None:
        self.reply_stream.stop_reply(self.reply_stream.reply)
    if self.current_turn.running:
        self.turn_task.cancel()
```

`interrupt_reply()` 先在当前轮 trace 标记打断，清空普通播放缓冲引用；存在流式回复路径时停止该 reply，当前轮仍运行才取消 turn_task。下一轮需要使用新的 Turn 和播放状态。进入流式播放后，除了 `turn_task.cancel()` 还需要 `stop_reply()`，因为流式回复有独立的停止路径，只取消任务不会自动清理独立的 Renderer 回复队列，已经发出的媒体也无法撤回。

## 三、有界音频队列及协程同步

**示例：会话级音频队列与结束标记**（[services/studio/session/audio_input.py](../../services/studio/session/audio_input.py#L20-L26)）

```python
def __init__(self, *, direct=False):
    self.resampler = AudioResampler(format="s16", layout="mono", rate=16000)
    self.asr_audio_queue = None if direct else asyncio.Queue(maxsize=BUFFERED_FRAMES + 1)
    self.asr_input_ended = False
```

`BUFFERED_FRAMES` 是 100；队列物理容量 101。receive() 在已有 100 块音频时抛出 asr_backpressure，单一音频生产任务按这个上限写入，为 finally 投递会话结束标记留出容量。

**示例：只在会话关闭时发送结束标记**（[audio_input.py](../../services/studio/session/audio_input.py#L93-L97)）

```python
def end_asr_input(self):
    if self.asr_audio_queue is not None and not self.asr_input_ended:
        self.asr_input_ended = True
        self.asr_audio_queue.put_nowait(None)
```

有重复结束调用时，asr_input_ended 保证 None 尾标记只在会话音频输入关闭时投递一次。与前端 ReadableStream.close() 相似，生产者停止后消费者可以读完队列；每个 Turn 的最终文本则通过 Future 单独交付。

**示例：录音结束如何完成 Future**（[services/studio/session/turn.py](../../services/studio/session/turn.py#L31-L41)）

```python
def end(self, reason):
    if self.recording:
        self.recording = False
        self.timer.cancel()
        self.trace.status = "processing"
        self.trace.mark("input.end", reason=reason, audio_ms=self.total // 32)
        if not self.transcript.done():
            self.transcript.set_result("")
```

`recording` 让重复 end 只执行一次。收到最终文本时 Session 先设置 Future；超时或异常结束时 end 填入空结果。会话级 Queue 在整个音频输入结束时传入 None，额外容量保证结束标记可入队。

**示例：Conversation 等待本轮最终文本**（[services/studio/session/conversation.py](../../services/studio/session/conversation.py#L75-L81)）

```python
async def recognize(self):
    text = await asyncio.shield(self.turn.transcript)
    if not text:
        raise ProviderError("asr_no_speech")
    self.turn.trace.mark("asr.end", characters=len(text))
    return text
```

这段 async def 消费的 Future 由 Session 的分段回调完成。正常终稿进入 LLM，超时或异常形成的空文本走 asr_no_speech。shield 避免 Conversation 的取消传播给外部生产者所持有的 Future，后面的例子会详细说明。

Future 由外部 set_result/set_exception 结算，等待者 await 它，这和 JS 里由构造器 resolve/reject 结算的 Promise 不同。下面的小例子可以看到重复设置的结果：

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

Event 可用于等待一次条件满足。JS 里单次通知常用 EventTarget，asyncio.Event 则是可重复 set/clear 的状态信号，已经 set 时 wait 会立即返回：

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

Lock 与 Semaphore：Lock 用于互斥访问，Semaphore 控制同时进入的任务数，两者都适用于协程，跨线程需使用线程同步工具。JS 里做互斥和限流常要引入第三方异步库，asyncio 直接提供这两个原语：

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

## 四、shield 与共享清理任务

**示例：共享关闭任务如何避免重复回收**（[services/studio/session/session_manager.py](../../services/studio/session/session_manager.py#L49-L74)）

```python
def _start_close(self, identifier):
    session = self._sessions.get(identifier)
    if session is None:
        return None
    if identifier not in self._closing:
        timer = self._leases.pop(identifier, None)
        if timer:
            timer.cancel()
        self._closing[identifier] = asyncio.create_task(self._release(session))
    return self._closing[identifier]

async def _release(self, session):
    try:
        await session.close()
    finally:
        self._sessions.pop(session.id, None)
        self._closing.pop(session.id, None)

async def close(self, identifier):
    # DELETE、断线、超时可能同时发生，共享清理任务，调用方取消不影响释放。
    task = self._start_close(identifier)
    if task is not None:
        await asyncio.shield(task)
```

`_start_close()` 在首次请求时取消租约定时器并记录清理任务，后续请求返回相同的任务。`_release()` 负责关闭后删除字典记录。`close()` 通过 shield 等待共享任务，即使某个 HTTP 请求取消等待，真正的资源回收仍可继续。DELETE 和租约超时同时触发时，`identifier not in self._closing` 阻止二次创建清理任务，`await asyncio.shield(task)` 则保证等待者取消不影响关闭。

JS 里 AbortSignal 与共享 Promise 常被用来做类似的取消隔离，Python 的 shield 防止等待者的取消传播给被保护的任务，但等待者本身仍会被取消：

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

## 五、实战与验收

- 用 fake 设计一个旧回复：旧任务 finally 记录释放，再创建新任务等待旧任务结束后打印 new reply。模拟正常切换和打断。
- 在上述示例中观察去掉 shield 会产生怎样的取消传播，并实测。
- 从 Session.on_asr_segment() 跟踪新分段、打断和轮次提交，再从 Turn.end() 跟踪计时器取消。
- 在第 14 课的项目测试环境中执行 `PYTHONPATH=services:tests/unit python -m unittest test_asr_stream`，观察一次 ASR 连接连续接收两个分段、重复终稿被忽略，以及旧播放任务的取消。尝试解释为什么队列的 None 与 Future 的 set_result(文本) 发生在不同时间。
- 阅读 test_session_manager.py 的 test 方法，选择与容量或 close 有关的测试验证。

- [ ] 能区分 Session、Turn、Conversation，画出正常与打断时序，并说清一条长连接与多个 Future 的生命周期。
- [ ] 能解释 Future、Event、Lock、Semaphore、shield 的用途与 JS 差异。
- [ ] 能说明为什么旧轮清理完成后再进行新轮回复，并解释并发关闭的资源所有权。
- [ ] 已运行 fake 练习并检查状态和清理顺序。

下一课：providers 与流式模型调用。
