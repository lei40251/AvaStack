# 第 10 课补充｜一句话说完后，谁还在收发音频和文本？

配合[第 10 课「外部取消和超时」](lesson-10.md)阅读。以下按 Studio 数字人对话模式的源码讲解，时序图中的消息内容和时间是示例。

**`send()` 在通话开始时启动一次。它的第一行可以执行整场通话。** 用户说完第一句话时，发送协程还在循环里，接收协程已经可以拿到终稿并交给数字人回复。

## 1. 为什么代码看起来刚发完就发 END？

先看 [ASRClient.stream_recognize()](../../services/studio/providers/asr_client.py#L59) 中的发送子任务。

```python
async def send():
    await send_asr_pcm(ws, audio)  # 可能持续几十分钟
    stopping.set()
    deadline.reschedule(asyncio.get_running_loop().time() + 3)
    await ws.send_json(ASR_END)
```

四行确实顺序执行。关键在第一行调用的 [send_asr_pcm()](../../services/studio/providers/asr_client.py#L37)。

```python
async def send_asr_pcm(ws, audio):
    pending = bytearray()
    while (part := await audio.get()) is not None:
        pending.extend(part)
        if len(pending) >= 1920:
            await ws.send_bytes(pending)
            pending.clear()
    if pending:
        await ws.send_bytes(pending)
```

把 `:=` 展开，循环的判断逻辑就很清楚了。

```python
while True:
    part = await audio.get()
    if part is None:
        break
    # 累积 PCM，够一批就发送，然后继续取下一块
```

| 音频队列的情况 | 发送协程的动作 |
|---|---|
| 取到说话声或静音 PCM | 累积字节，达到 1920 字节就发送，继续循环 |
| 队列暂时为空 | 暂停在 `await audio.get()`，等新数据，接收协程仍能运行 |
| 取到明确放入的 `None` | 跳出循环，发完剩余字节，返回到 `send()` |

**空队列和取到 `None` 有什么区别？** 可以类比 JS 的流读取。暂时没有数据时，`await reader.read()` 继续等。读到 `done: true` 才表示流已经结束。这里用队列里的 `None` 表达结束。

谁放入 `None`？[AudioInput.end_asr_input()](../../services/studio/session/audio_input.py#L99) 在音频采集结束或会话关闭时执行 `put_nowait(None)`，并防止重复放入。用户停顿或说完一句话不会触发这个操作。音轨提前结束也可以触发它，所以挂断只是常见情形之一。

## 2. 发送还没结束，谁在接收识别文本？

[同一个 WebSocket 上的两个任务](../../services/studio/providers/asr_client.py#L78)分工如下。代码节选省略了消息类型过滤和错误处理。

```python
async with asyncio.TaskGroup() as group:
    group.create_task(send())       # 子任务负责发音频
    async for message in ws:        # 父任务继续读识别消息
        event = json.loads(message.data)
        if event.get("is_final") is True:
            if stopping.is_set():
                return
            continue
        if not stopping.is_set():
            on_segment(event)
```

`group.create_task(send())` 安排子任务后，父任务就进入接收循环。父任务没有在这里写 `await send()`。如果改成直接等待，父任务就得等音频输入结束，才能走到读取文本的代码。

```mermaid
sequenceDiagram
    participant Q as 采集与音频队列
    participant TX as 子任务 send
    participant A as FunASR
    participant RX as 父任务 stream_recognize
    participant C as Session 与 Conversation
    RX->>A: 建立 WebSocket 并发送启动参数
    RX->>TX: create_task 调度发送
    par 发送协程持续运行
        loop 直到取到 None
            Q->>TX: 取出 PCM，队列为空时等待
            TX->>A: 累积够一批后发送
        end
    and 接收协程持续运行
        loop 每个有效语音分段
            A-->>RX: 在线文本
            RX->>C: on_segment 创建本轮并更新预览
            A-->>RX: slice_type=2 终稿
            RX->>C: on_segment 提交本轮 Future
            C->>C: 开始生成并播放回复
        end
    end
```

图中展示通话期间的并发分工。发送子任务结束后，父任务还会继续等识别流结束确认，见第 4 节。

## 3. 一条连接上怎样完成两轮对话？

```mermaid
sequenceDiagram
    participant U as 用户
    participant S as Studio
    participant A as FunASR
    participant R as LLM、TTS 与播放
    S->>A: 建立一次 WebSocket，发送启动参数
    Note over S,A: stopping 为 False，尚无 3 秒截止时间
    loop 两轮对话，第一轮问好，第二轮咨询保险
        U->>S: 开口说话
        S->>A: 持续发送 PCM
        A-->>S: 新分段的首条有效文本
        S->>S: 创建 Turn 和 Future，开始 15 秒计时
        U->>S: 停顿，麦克风仍在采集
        S->>A: 继续发送音频，包括静音
        A-->>S: 本句终稿 slice_type=2
        S->>S: set_result 后结束本轮输入，取消 15 秒计时
        S->>R: 使用终稿生成回复
        R-->>U: 播放数字人回复
        Note over S,A: 复用原连接，未发送 ASR_END
    end
    U->>S: 挂断
    S->>S: 结束采集，队列放入 None
    S->>A: 发完队列里剩余 PCM
    S->>A: 设置停止标志和截止时间，立即发送 ASR_END
    A-->>S: is_final=true
    S->>A: 退出 WebSocket 上下文，关闭连接
```

[Session.on_asr_segment()](../../services/studio/session/session.py#L117) 把有效终稿写入 `turn.transcript`。[Conversation.recognize()](../../services/studio/session/conversation.py#L81) 等待这个 Future，取得文本后继续处理。每轮 Future 只能完成一次，下一轮会创建新的 Future。长连接和音频队列可以复用。

## 4. 说完最后一句就挂断，终稿还能交给业务吗？

**不能保证。** 下面画的是挂断先于终稿到达的一种可能顺序。

```mermaid
sequenceDiagram
    participant U as 用户
    participant S as Session 与采集
    participant TX as 发送子任务
    participant A as FunASR
    participant RX as 接收父任务
    U->>S: 说完最后一句
    A-->>RX: 只返回了在线预览
    RX->>S: 更新本轮预览
    U->>S: 立即挂断
    S->>S: closed=True，结束本轮，未完成的 Future 填空文本
    S->>TX: 采集结束，队列尾部放入 None
    TX->>A: 发完剩余音频
    TX->>TX: stopping.set()，截止时间设为当前时间加 3 秒
    TX->>A: 立即发送 ASR_END
    Note over TX,RX: send 返回，接收父任务仍然运行
    opt 最后一句的终稿此时才到
        A-->>RX: slice_type=2
        RX->>RX: stopping 已置位，跳过 on_segment
    end
    alt 截止前收到结束确认
        A-->>RX: is_final=true
        RX->>RX: 正常退出并关闭连接
    else 到期仍未确认
        RX->>RX: 触发超时取消，执行退出清理
    end
```

即使消息在 `stopping.set()` 之前到达，[Session.on_asr_segment()](../../services/studio/session/session.py#L117) 也会在 `closed` 或 `capture_ended` 为真时直接返回。因此，发完剩余 PCM、收到流结束确认、业务拿到最后一句终稿，是三个独立的观察点。若业务要求完整转写，需要单独验证末句保存，不能用关闭成功代替。

## 5. 为什么要有 stopping 和多个计时器？

- `stopping.set()` 让接收侧知道已经开始收尾。它不会主动关闭连接。`await asyncio.sleep(0)` 只让出执行权，不能传递停止状态。
- 这段代码只用到 `set()` 和 `is_set()`，也可以用外层布尔变量和内层 `nonlocal stopping` 表达。换成布尔值不会改变发送循环的持续时间。使用 `Event` 还可以让其他协程通过 `await stopping.wait()` 等待信号。
- `deadline.reschedule(loop.time() + 3)` 立即更新截止时间。假设第 100 秒发完 PCM，就在第 100 秒尝试发送 `ASR_END`。第 100.2 秒收到确认即可退出。到第 103 秒还没完成才触发超时，清理可能额外耗时。

| 时间 | 从何时开始 | 到期时的处理 |
|---|---|---|
| [单轮 15 秒](../../services/studio/session/turn.py#L25) | 为有效语音分段创建 Turn 时 | 结束本轮输入，未收到终稿则用空文本解除等待。正常提前收到终稿会取消计时，不计入 LLM 和播放时间 |
| [识别流 3 秒](../../services/studio/providers/asr_client.py#L67) | 读到队列结束标记并发完剩余 PCM 后，发送 ASR_END 前 | 触发超时，结束 ASR 收尾等待 |
| [会话关闭时外层 5 秒](../../services/studio/session/session.py#L230) | 关闭流程执行 `wait_for(self.asr_task, timeout=5)` 时 | 若 ASR 任务仍未结束，发起取消并等待清理。它与内层 3 秒可能重叠 |

回看代码时，先找 `audio.get()` 在等谁放入 `None`，再看 `async for message in ws` 把文本交给谁。这样就能分清一句话结束和整条音频流结束。
