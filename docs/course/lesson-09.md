# 第 09 课｜异步编程基础

> 本课目标：理解 `async/await` 与事件循环，这是 Studio 的核心机制。从 `app.py` 的 `lifespan()` 入手，讲清同步与异步的区别。

---

## 一、为什么需要异步

Studio 是一个网络服务：同时处理多路对话，每路对话都要调用 ASR、LLM、TTS 等远程服务。这些调用都要**等待网络响应**——如果等的时候什么都不干，一个请求就会卡住整个程序。

同步程序里，等待是"死等"：

```python
# 同步：依次执行，等 A 的时候 B 只能干等
result_a = call_asr()    # 可能等 2 秒
result_b = call_llm()    # 再等 2 秒
```

异步程序里，等待时可以把 CPU 让给别人：

```python
# 异步：等 A 的时候去处理别的请求
result_a = await call_asr()
result_b = await call_llm()
```

一句话：**异步让"等待 I/O"的时间不浪费**，一个进程能同时服务很多连接。这正是 Studio 单进程处理多路会话的基础。

---

## 二、`async def` 与协程

不含 yield 的 async def 定义协程函数（调用后产生协程对象）。若函数体包含 yield，则定义异步生成器函数，第 11 课详讲：

关闭会话 API 的真实协程函数（[app.py](../../services/studio/api/app.py#L100-L102)）

```python
async def close_session(self, request):
    await self.sessions.close(request.match_info["session"])
    return web.json_response({"closed": True})
```

async def 定义协程函数，self 是 StudioApp 实例，request 是 aiohttp 请求。调用 `studio.close_session(request)` 产生协程对象，直到 await 或调度才执行关闭操作并生成响应。

**对照 JS**：`async def close_session(self, request)` 相当于 JS 异步方法 `async closeSession(request) { ... }`。但 Python 调用函数时仅创建 coroutine，JS 会立即开始执行函数体。用 Python 的 type(coro).__name__ 可以观察 coroutine 类型；如果仅创建用于观察，应 close() 以避免未等待的警告。

看 `app.py` 第 55 行的真实代码：

```python
async def lifespan(self, app):
    ...
```

完整的 lifespan 函数体含有 yield，因此是异步生成器函数，由 aiohttp 的 cleanup_ctx 驱动启动和退出；它不是可以直接 await 的普通协程。

---

## 三、`await`：等待并让出控制权

`await` 可以等待协程、Task、Future 等 awaitable。若目标尚未就绪且发生挂起，事件循环可以去执行别的任务；如果立即完成，就不一定发生任务切换。

```python
await self.sessions.close_all()
```

这是 `lifespan()` 第 73 行。`close_all()` 是异步方法，用 `await` 等它完成。若 close_all 等待尚未完成的 I/O 或任务，当前执行会挂起，事件循环可处理其它任务。

**规则**：`await` 只能出现在 `async def` 函数里。所以异步会"传染"——一个函数用了 `await`，它自己就得是 `async def`，调用它的地方往往也要 `await`。

**对照 JS**：两者均可以等待异步结果，但 Python 只允许 awaitable，且 await 裸协程或已完成的对象不保证一定让出事件循环。JS 里 `await fetch(url)` 和 Python 里 `await fetch(url)` 写法几乎相同。普通 Python 脚本里的 await 需要位于 async def 中；JS 模块还支持顶层 await。你在前端理解的"async 传染"可以直接套用。

---

## 四、事件循环（event loop）

事件循环是异步编程的"调度器"：它维护一堆协程，哪个协程在等 I/O 就暂停它，转而执行别的；等 I/O 完成了再唤醒它。

**对照 JS**：这就是浏览器和 Node.js 的事件循环——两者共享事件循环的基本思想，但具体调度规则不同。你在前端理解的"宏任务/微任务""调用栈清空后执行回调"这套模型能帮助理解 asyncio，但不能直接套用 JS 的宏任务/微任务执行顺序。JS 的事件循环由浏览器/Node 自动跑，Python 的由 asyncio/aiohttp 跑。

类比：一个厨师（事件循环）同时盯着多个锅（协程）。A 锅在炖（等 I/O），他就去翻 B 锅；B 锅也要等，就去看 C 锅。谁好了就处理谁——一个人同时照看很多锅。

Studio 是网络服务，事件循环通常由 aiohttp 框架启动和管理（第 15 课讲 API 和 app，第 21 课讲运行）。你写的代码只需 `async def` + `await`，框架负责跑事件循环。

**示例：麦克风输入从普通方法进入异步任务**（[services/studio/session/session.py](../../services/studio/session/session.py#L96-L108)）

```python
def attach(self, track):
    if self.closed or self.asr_task is not None:
        return
    if self.audio_capture_task is None or self.audio_capture_task.done():
        self.capture_ended = False
        if self.direct_stream is None:
            self.asr_task = asyncio.create_task(self.audio_input.stream_input(self))
        if self.reply_stream is not None and self.render_task is None:
            self.render_task = asyncio.create_task(self.render_output())
        self.audio_capture_task = asyncio.create_task(self.audio_input.receive(self, track))
```

`attach()` 是普通方法，内部调用 `asyncio.create_task()` 将协程交给当前事件循环调度。对话会话启动一个持续 FunASR 识别任务，原声直驱会话跳过识别；按需启动回复渲染任务，最后启动持续接收麦克风轨的任务。任务引用保存在 Session 上，供后续状态判断及关闭时回收。

这里为什么这样写，可以先问自己：为什么这里只创建任务，不能直接在普通 `def attach()` 中写 `await self.audio_input.receive(self, track)`？

## 五、用 `lifespan()` 串起来

看 `app.py` 第 54–75 行的完整代码：

```python
# 在应用生命周期内共享 HTTP 连接池，退出时先回收活动会话
async def lifespan(self, app):
    self.settings.data_dir.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as http_client:
        for engine, selected in self.tts_settings.items():
            self.tts_providers[engine] = ModelClients(http_client, selected)
        sip = None
        if self.settings.sip_port:
            from ..sip.signaling import SipEndpoint
            sip = SipEndpoint(self.settings, self.sessions, self.tts_providers["melo"])
            sip.start()
        try:
            yield
        finally:
            if sip:
                sip.accepting = False
            await self.sessions.close_all()
            if sip:
                await sip.stop()
```

逐段理解：

1. `async def lifespan` 与函数体中的 yield —— 异步生成器，作为应用生命周期钩子；
2. `async with aiohttp.ClientSession(...)` —— 异步上下文管理器（第 12 课详讲），共享 HTTP 连接池；
3. `for engine, ...` —— 为每个 TTS 引擎创建客户端（第 8 课的 `tts_settings` 字典在这里被用到）；
4. `try: yield` —— 应用运行期间挂起在这里；
5. `finally` 里 `await self.sessions.close_all()` —— **异步地**安排关闭所有会话，退出上下文时触发（第 7 课的 finally + 本课 await 的结合）。

这段代码浓缩了前面好几课的知识：类方法、字典遍历、上下文管理、异常清理，现在又加上了异步。

---

## 六、同步 vs 异步对照

| 方面 | 同步 | 异步 |
| --- | --- | --- |
| 定义 | `def` | `async def` |
| 等待 | 同步阻塞调用会占用当前线程 | `await` 在真正挂起时让出控制权 |
| 并发 | 可通过多线程/多进程等并行执行同步操作 | asyncio 默认在单线程事件循环协作执行任务 |
| 适合 | CPU 密集、简单脚本 | I/O 密集（网络、数据库） |
| 本项目 | 少量工具函数 | 服务主体（会话、请求、模型调用） |

**对照 JS**：表格里的"异步"一列几乎就是 JS 的 async 模型。`asyncio.gather(...)` ≈ `Promise.all([...])`，`asyncio.sleep(1)` ≈ `new Promise(r => setTimeout(r, 1000))`，启动协程的 `asyncio.run(main())` ≈ JS 里顶层直接 `await main()`（浏览器/Node 自动驱动）。独立 Python 脚本通常使用 asyncio.run 进入事件循环；框架已经启动循环时应使用其现有异步上下文。

**注意**：异步不是"更快"，而是"等待时能做别的事"。如果代码是纯计算（CPU 密集），异步没有优势，甚至更慢。它的价值在 I/O 等待多的场景——正好是 Studio 这种网络服务。

---

## 七、动手任务

在独立 Python 脚本中体验异步（用 `asyncio.run` 启动协程）：

```python
import asyncio

async def hello():
    await asyncio.sleep(1)
    return "done"

print(asyncio.run(hello()))
```

输出 done。

再对比并发效果：

```python
import asyncio

async def task(n):
    await asyncio.sleep(1)
    return n

async def main():
    return await asyncio.gather(task(1), task(2), task(3))

print(asyncio.run(main()))
```

输出 [1, 2, 3]，约 1 秒完成。

`asyncio.gather` 让三个任务并发——三个 1 秒的等待重叠执行，总耗时约 1 秒。这就是异步的威力（第 10 课会深入任务编排）。

再打开 `app.py` 第 54–75 行，找出所有 `async`、`await`、`async with`。

---

**读这份代码时的一个提醒**：直接调用 `async def` 的会话或模型客户端方法而忘记 await，可能导致操作根本没有执行。在 aiohttp 的事件循环中再次调用 asyncio.run 也会产生错误，应该沿已有调用链 await。

## 八、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能说出异步解决的核心问题（等待 I/O 时不浪费时间）；
- [ ] 能区分 `def` 与 `async def`、`await` 的作用；
- [ ] 能解释事件循环的角色；
- [ ] 能读懂 `lifespan()` 里的异步操作；
- [ ] 完成动手任务。

---

## 九、下一课预告

**第 10 课｜并发与任务编排**：掌握 `asyncio.TaskGroup` 与 `create_task`，用 `Conversation.stream_reply()` 理解 Studio 如何同时跑多路流水（LLM 分句、TTS 合成、渲染、播放）。

---

## 十、说明

`asyncio.run()` 是 Python 3.7+ 提供的入口，用来启动最外层的协程。项目里由 aiohttp 框架负责启动事件循环，不需要手动调 `asyncio.run()`——这里只是为了在交互环境里练习。
