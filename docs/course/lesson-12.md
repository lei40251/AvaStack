# 第 12 课｜上下文管理与资源生命周期

> 目标：掌握 with、async with、文件 I/O、异步上下文管理器和清理顺序；理解 Studio 的应用生命周期。

## 一、文件读写与关闭

先看两段等价写法在资源释放路径上的差别。JS 习惯用 try/finally 显式释放资源；Python 的 with 则调用资源约定的进入和退出方法。

```javascript
function run() {
  console.log('open')
  try {
    console.log('use')
    throw new Error('failed')
  } finally {
    console.log('close')
  }
}
try { run() } catch (error) { console.log('caught') }
```

```python
class Resource:
    def __enter__(self):
        print("open")
        return self

    def __exit__(self, exc_type, exc, tb):
        print("close")
        return False

try:
    with Resource():
        print("use")
        raise ValueError("failed")
except ValueError:
    print("caught")
```

两者输出 open、use、close、caught。Python 调用者无需写 finally；退出方法收到异常信息。其返回 True 可以抑制异常，默认应保留异常。进入方法自身失败时，Python 不会调用同一个管理器的退出方法；进入阶段需要对已建立的资源负责。

**示例：实际诊断文件的写入和原子替换**（[services/studio/diagnostics/trace.py](../../services/studio/diagnostics/trace.py#L85-L99)）

```python
    async def save(self, directory: Path):
        target = directory / self.session / (self.identifier + ".json")
        content = json.dumps(self.snapshot(), ensure_ascii=False, indent=2)
        await asyncio.to_thread(write_atomic, target, content)


def write_atomic(target, content):
    # 写完再替换，避免并行下载读到半份 JSON。
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(target)
```

`save()` 生成目标 Path 和 JSON 文本，`asyncio.to_thread()` 将阻塞文件操作交给线程。`write_atomic()` 先确保目录存在，把完整数据写入临时文件，再把临时文件替换为目标文件。这能避免读取者看到写入一半的最终文件。

读 write_atomic 时，可以想想：如果执行在 `temp.write_text()` 之后、`temp.replace()` 之前失败，已有最终文件会受到什么影响？

RendererClient 用 with 封装 WAV（[renderer_client.py](../../services/studio/providers/renderer_client.py#L51-L55)）

```python
stream = io.BytesIO()
with wave.open(stream, "wb") as wav:
    wav.setparams((1, 2, self.settings.tts_sample_rate, 0, "NONE", "not compressed"))
    wav.writeframes(pcm)
```

io.BytesIO 创建内存中的二进制流，wave.open 打开 WAV 写入上下文。setparams 声明单声道、每样本 2 字节和 TTS 采样率，writeframes 写入 PCM。退出 with 时 wave 写完头部，随后可发送完整的 WAV 数据。

文件模式也有差别：JS 文件 API 常把编码、Buffer 作为选项；Python 的 open 在文本模式返回 str、二进制模式返回 bytes，encoding 只用于文本模式。以下临时文件实验用于验证文本模式、二进制模式和发生异常后的关闭行为。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

with TemporaryDirectory() as directory:
    path = Path(directory) / "sample.txt"
    with open(path, "w", encoding="utf-8") as file:
        file.write("你好")
    try:
        with open(path, "r", encoding="utf-8") as file:
            print(file.read())
            raise RuntimeError("simulate")
    except RuntimeError:
        print(file.closed)

    with open(path, "rb") as file:
        print(len(file.read()))
```

输出 你好、True、6。with 退出时关闭文件，变量 file 仍存在但文件已不可读写。w 会截断已有文件，因此练习使用临时目录；rb 不执行文本解码，适合音频、图像和网络载荷。

## 二、异步上下文管理器

**[随堂推演：第二次 yield 把 200 交给了谁？](lesson-12-async-context.md)** 从缩进和计数器开始，逐步加回异步生成器、退出检查和装饰器。每一步都有完整代码、预测题和可展开的答案。

async with 会 await `__aenter__` 和 `__aexit__` 的结果，使连接建立、响应回收等步骤能够等待异步 I/O。JS 在支持相关运行时或库时可以用 using/await using、也可以显式调用 dispose 表达类似约定；Python 的上下文管理器则通过 `__enter__`/`__exit__` 或 `__aenter__`/`__aexit__` 实现协议。contextlib.asynccontextmanager 可以把异步生成器包装为上下文管理器；yield 前是进入，yield 后是退出。只有一次 yield，资源使用阶段的异常会回到 yield 所在位置。

异步 HTTP 响应是实际的异步上下文管理器（[renderer_client.py](../../services/studio/providers/renderer_client.py#L32-L40)）

```python
async def idle_video(self, url=None):
    async with self.http.get(
        url or self.settings.render_url + "/idle", timeout=aiohttp.ClientTimeout(total=2)
    ) as response:
        response.raise_for_status()
        data = await response.read()
    video = await asyncio.to_thread(decode_video, data, native_size=True)
    return video.frames[0]
```

进入 http.get 的异步上下文后校验状态并 await 读取完整响应体；退出上下文后将解码放在线程执行。这样网络响应的生命周期被限制在 async with 内。

下面独立实现一个上下文管理器，验证进入和退出方法的调用顺序。

```python
import asyncio
from contextlib import asynccontextmanager

@asynccontextmanager
async def connection(name):
    print("open", name)
    try:
        await asyncio.sleep(0)
        yield name
    finally:
        await asyncio.sleep(0)
        print("close", name)

async def main():
    async with connection("HTTP") as http:
        async with connection("session") as session:
            print("use", http, session)

asyncio.run(main())
```

输出 open HTTP、open session、use HTTP session、close session、close HTTP。内层依赖外层资源，释放顺序相反。取消也会触发清理，只要清理协程能继续运行；反复取消或清理自身失败时需要明确处理策略。

## 三、应用生命周期、异步生成器关闭

**示例：aiohttp 如何在启动与清理间共享连接池**（[services/studio/api/app.py](../../services/studio/api/app.py#L64-L88)）

```python
async def lifespan(self, app):
    self.settings.data_dir.mkdir(parents=True, exist_ok=True)
    # 所有会话共用 HTTP 连接池，退出时先关闭会话，再关闭连接池。
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as http_client:
        # 合成缓存按引擎隔离，同一句话也要使用所选音色合成。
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

进入 `async with` 后创建共享 HTTP 连接池，为各语音引擎构造客户端；根据配置启动 SIP。`yield` 把控制权交还给 aiohttp，应用处于运行阶段，直到框架恢复生成器进入 finally。先停止 SIP 接纳新连接，再关闭现有会话和 SIP，最后退出 HTTP 上下文释放连接池。

读这段 lifespan 时，可以想想：为什么应在关闭 HTTP 连接池之前执行 `sessions.close_all()`？若直接去掉 yield，aiohttp 还如何区分启动和清理阶段？

打开 [app.py](../../services/studio/api/app.py)，create_app() 将 studio.lifespan 注册到 application.cleanup_ctx。该函数是供 aiohttp 消费的异步生成器。

- 启动：创建数据目录；async with aiohttp.ClientSession(timeout=...) 创建共享客户端；根据 TTS 配置创建 ModelClients；如果启用 SIP，再启动 SipEndpoint。
- yield：应用处于运行阶段。多个 session 通过 ModelClients 共用 HTTP 客户端。
- finally：将 SIP 的 accepting 置 False，await self.sessions.close_all()，再 await sip.stop()（若启用）；随后退出 ClientSession 的 async with，关闭连接池。

关闭会话需要连接池仍可用，否则模型流和会话清理可能同时遇到已关闭连接。实际代码中 SIP 启动先于主体 try/yield；SipEndpoint.start() 自身负责部分初始化失败后的 libDestroy。学习时应区分进入失败、业务异常和正常关闭。

<a id="gather-cancellation"></a>

### B 失败后，谁会取消 C？谁会等待 C？

[SessionManager.close_all()](../../services/studio/session/session_manager.py#L81-L83) 用 `gather(..., return_exceptions=True)` 并发关闭会话。把 `return_exceptions` 读作**把异常当作结果返回**。记住两件事就够了：**True 收集异常，False 传播异常。两者都不会因为 B 抛出普通异常而取消 C。**

假设 A、B、C 同时开始，A 在第 1 秒成功，B 在第 2 秒抛出 `ValueError`，C 原本需要 3 秒。下表假设没有外部取消，事件循环保持运行。

| 方式 | B 失败时会请求取消 C 吗？ | 调用方等到什么时候？ |
|---|---|---|
| `gather(..., return_exceptions=True)` | 不会 | 约第 3 秒，C 完成后按输入顺序返回结果，B 的位置是异常对象。类似 JS 的 `Promise.allSettled()`，结果结构不同 |
| `gather(...)`，默认 `False` | 不会 | 约第 2 秒就向调用方抛出 B 的异常，C 可以继续运行。类似 JS 的 `Promise.all()` |
| `asyncio.TaskGroup` | 会 | 退出任务组前等 C 处理取消、完成清理，再向外抛出异常组。清理耗时也要算进去 |

**为什么默认的 gather 有时看起来取消了 C？** 如果 B 的异常让 `main()` 提前结束，`asyncio.run()` 在关闭事件循环前会请求取消并等待剩余任务。即使 `main()` 捕获异常后立即返回，C 也可能因此被取消。如果 `main()` 捕获异常后继续运行到第 3 秒以后，C 就有时间正常完成。

另外，直接调用 `task_c.cancel()`，或者取消仍在等待的 `gather`，也会请求取消 C。后者与 `return_exceptions` 的取值无关。若默认的 `gather` 已经抛出 B 的异常并结束，此时再调用它的 `cancel()` 就不会取消 C。

回到 Studio，单个会话关闭失败时，`close_all()` 仍会等其他会话的关闭调用结束，再由上层停止 SIP。它没有读取返回列表，因此不能据此认定所有会话都关闭成功。[close()](../../services/studio/session/session_manager.py#L74-L79) 还用 `asyncio.shield()` 保护共享清理任务，取消等待它的协程不会把这次取消传给底层清理任务。

### 提前退出时关闭异步生成器

JS 的 `for await...of` 提前跳出时会调用迭代器提供的 `return()` 并等待结果。Python 的 `async for` 提前 `break` 时，不能保证立即关闭异步生成器。[Studio 的 LLM 分句代码](../../services/studio/providers/llm_client.py#L90-L95) 用 `aclosing` 包住 `_reply_chunks()`，离开 `async with` 时会等待 `aclose()`，让生成器退出内部的 HTTP 响应上下文。

下面的独立示例只消费第一段。将 `break` 后的打印放在两个代码块之间，可以看清关闭时机。

```python
import asyncio
from contextlib import aclosing

async def chunks():
    try:
        yield "第一段"
        yield "第二段"
    finally:
        print("关闭流")

async def main():
    async with aclosing(chunks()) as stream:
        async for chunk in stream:
            print(chunk)
            break
        print("已跳出循环")
    print("已退出上下文")

asyncio.run(main())
```

输出顺序为「第一段 → 已跳出循环 → 关闭流 → 已退出上下文」。

### 第 12 课总结

- **资源何时释放？** 成功进入 `with` 或 `async with` 后，退出时自动调用退出方法。多个上下文按进入的逆序退出。进入阶段失败时，已经获取的部分资源需要自行清理。
- **异常去了哪里？** `finally` 执行清理，异常默认继续传播。清理代码本身也可能失败，同一个 `finally` 后面的语句可能被跳过。
- **谁在使用资源？** `@asynccontextmanager` 正常路径只 `yield` 一次。Studio 的 `lifespan` 由 aiohttp 包装，启动时运行到 `yield`，服务期间暂停，关闭时恢复。
- **Studio 按什么顺序退出？** 正常路径先拒绝新 SIP 呼叫，再并发关闭会话，停止 SIP，最后释放共享 HTTP 连接池。`gather(return_exceptions=True)` 等待各会话结束，把单个任务的异常收进结果列表。

本课讲解与随堂推演已结束，以下独立动手与验收待完成。

<a id="practice"></a>
## 四、动手与验收

将 connection 示例扩展为一个共享客户端和两个会话：
- 正常完成时记录创建及关闭顺序。
- 在内层会话初始化时报错，观察已打开的外层资源是否仍关闭；如果进入方法先分配了一部分资源再失败，添加相应 finally 清理。
- 把使用阶段改为 await asyncio.sleep(10)，从外部取消使用任务并 await 它，捕获 CancelledError 后观察日志。
- 使用裸异步生成器 yield 多个值并在 finally 打印 close，用 aclosing 包装后提前 break，检查退出时刻。

- [ ] 能解释 with/async with 与 JS try/finally 的行为差异，预测文件关闭示例。
- [ ] 能编写同步/异步上下文管理器，解释进入失败和正常退出的区别。
- [ ] 能画出 Studio 生命周期和资源所有者，说明先关会话再关共享客户端的原因。
- [ ] 能演示正常、异常与取消三个场景并验证清理。

下一课：线程、进程、GIL 与内存管理。
