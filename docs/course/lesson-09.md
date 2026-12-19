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

用 `async def` 定义的函数叫**协程（coroutine）**：

```python
async def fetch(url):
    ...
```

**对照 JS**：`async def fetch(url):` 就是 JS 的 `async function fetch(url) {}`——关键字几乎一样（Python 用 `async def`，JS 用 `async function`；箭头函数则是 `async () => {}`）。这是你最有优势的一课。

调用协程不会立即执行，而是返回一个协程对象，需要交给事件循环调度：

```python
>>> fetch("http://x")     # 只是创建对象，没执行
<coroutine object fetch at 0x...>
```

看 `app.py` 第 55 行的真实代码：

```python
async def lifespan(self, app):
    ...
```

`lifespan` 是协程，因为里面要做异步操作（等待应用运行、关闭会话）。

---

## 三、`await`：等待并让出控制权

`await` 用来等待另一个协程完成。关键语义：**等待期间，当前协程暂停，事件循环可以去跑别的协程**。

```python
await self.sessions.close_all()
```

这是 `lifespan()` 第 73 行。`close_all()` 是异步方法，用 `await` 等它完成。等待期间程序不会干等，可以去处理其他任务。

**规则**：`await` 只能出现在 `async def` 函数里。所以异步会"传染"——一个函数用了 `await`，它自己就得是 `async def`，调用它的地方往往也要 `await`。

**对照 JS**：`await` 的语义和 JS 完全一致——都是"等 Promise/coroutine 完成，期间让出控制权"。JS 里 `await fetch(url)` 和 Python 里 `await fetch(url)` 写法几乎相同。唯一的语法约束也一样：JS 里 `await` 只能在 `async` 函数里用，Python 里只能在 `async def` 里用。你在前端理解的"async 传染"可以直接套用。

---

## 四、事件循环（event loop）

事件循环是异步编程的"调度器"：它维护一堆协程，哪个协程在等 I/O 就暂停它，转而执行别的；等 I/O 完成了再唤醒它。

**对照 JS**：这就是浏览器和 Node.js 的事件循环——同一个概念，同样的调度方式（单线程、非阻塞、任务队列）。你在前端理解的"宏任务/微任务""调用栈清空后执行回调"这套模型，和 Python asyncio 的事件循环是同一套思想，只是 API 名字不同。JS 的事件循环由浏览器/Node 自动跑，Python 的由 asyncio/aiohttp 跑。

类比：一个厨师（事件循环）同时盯着多个锅（协程）。A 锅在炖（等 I/O），他就去翻 B 锅；B 锅也要等，就去看 C 锅。谁好了就处理谁——一个人同时照看很多锅。

Studio 是网络服务，事件循环通常由 aiohttp 框架启动和管理（第 14 课讲 app 启动）。你写的代码只需 `async def` + `await`，框架负责跑事件循环。

---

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

1. `async def lifespan` —— 协程，异步生命周期钩子；
2. `async with aiohttp.ClientSession(...)` —— 异步上下文管理器（第 12 课详讲），共享 HTTP 连接池；
3. `for engine, ...` —— 为每个 TTS 引擎创建客户端（第 8 课的 `tts_settings` 字典在这里被用到）；
4. `try: yield` —— 应用运行期间挂起在这里；
5. `finally` 里 `await self.sessions.close_all()` —— **异步地**关闭所有会话，退出时必执行（第 7 课的 finally + 本课 await 的结合）。

这段代码浓缩了前面好几课的知识：类方法、字典遍历、上下文管理、异常清理，现在又加上了异步。

---

## 六、同步 vs 异步对照

| 方面 | 同步 | 异步 |
| --- | --- | --- |
| 定义 | `def` | `async def` |
| 等待 | 直接调用，阻塞 | `await`，让出控制权 |
| 并发 | 靠多线程/多进程 | 单线程事件循环 |
| 适合 | CPU 密集、简单脚本 | I/O 密集（网络、数据库） |
| 本项目 | 少量工具函数 | 服务主体（会话、请求、模型调用） |

**对照 JS**：表格里的"异步"一列几乎就是 JS 的 async 模型。`asyncio.gather(...)` ≈ `Promise.all([...])`，`asyncio.sleep(1)` ≈ `new Promise(r => setTimeout(r, 1000))`，启动协程的 `asyncio.run(main())` ≈ JS 里顶层直接 `await main()`（浏览器/Node 自动驱动）。唯一多出来的是 Python 需要显式 `asyncio.run()` 这个入口。

**注意**：异步不是"更快"，而是"等待时能做别的事"。如果代码是纯计算（CPU 密集），异步没有优势，甚至更慢。它的价值在 I/O 等待多的场景——正好是 Studio 这种网络服务。

---

## 七、动手任务

在 Python 交互环境里体验异步（用 `asyncio.run` 启动协程）：

```python
>>> import asyncio
>>> async def hello():
...     await asyncio.sleep(1)
...     return "done"
>>> asyncio.run(hello())
'done'
```

再对比并发效果：

```python
>>> async def task(n):
...     await asyncio.sleep(1)
...     return n
>>> async def main():
...     return await asyncio.gather(task(1), task(2), task(3))
>>> asyncio.run(main())   # 约 1 秒完成，不是 3 秒
[1, 2, 3]
```

`asyncio.gather` 让三个任务并发——三个 1 秒的等待重叠执行，总耗时约 1 秒。这就是异步的威力（第 10 课会深入任务编排）。

再打开 `app.py` 第 54–75 行，找出所有 `async`、`await`、`async with`。

---

## 八、本课验收标准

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
