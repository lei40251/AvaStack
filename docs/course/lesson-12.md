# 第 12 课｜上下文管理与资源生命周期

> 目标：掌握 with、async with、文件 I/O、异步上下文管理器和清理顺序；理解 Studio 的应用生命周期。

## 一、与 JS/TS 的关键差异

| JS/TS | Python |
| --- | --- |
| try/finally 显式释放资源 | with/async with 调用资源约定的进入和退出方法 |
| 支持相关运行时/库时，using/await using 或显式 dispose | 上下文管理器通过 __enter__/__exit__ 或 __aenter__/__aexit__ 实现协议 |
| async generator 的 return/close 依 API 实现 | aclosing 可在提前退出时显式等待异步生成器关闭 |
| JS 文件 API 常将编码、Buffer 作为选项 | open 的文本模式返回 str，二进制模式返回 bytes；encoding 只用于文本模式 |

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

两者输出 open、use、close、caught。Python 调用者无需写 finally；退出方法收到异常信息。其返回 True 可以抑制异常，默认应保留异常。进入方法自身失败时，Python 不会调用同一个管理器的退出方法；进入阶段需对已建立的资源负责。

## 二、文件读写与关闭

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

## 三、异步上下文管理器

async with 会 await __aenter__ 和 __aexit__ 的结果，使连接建立、响应回收等步骤能够等待异步 I/O。contextlib.asynccontextmanager 可以把异步生成器包装为上下文管理器；yield 前是进入，yield 后是退出。只有一次 yield，资源使用阶段的异常会回到 yield 所在位置。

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

## 四、应用生命周期、异步生成器关闭

打开 [app.py](../../services/studio/api/app.py)，create_app() 将 studio.lifespan 注册到 application.cleanup_ctx。该函数是供 aiohttp 消费的异步生成器。

- 启动：创建数据目录；async with aiohttp.ClientSession(timeout=...) 创建共享客户端；根据 TTS 配置创建 ModelClients；如果启用 SIP，再启动 SipEndpoint。
- yield：应用处于运行阶段。多个 session 通过 ModelClients 共用 HTTP 客户端。
- finally：将 SIP 的 accepting 置 False，await self.sessions.close_all()，再 await sip.stop()（若启用）；随后退出 ClientSession 的 async with，关闭连接池。

关闭会话需要连接池仍可用，否则模型流和会话清理可能同时遇到已关闭连接。实际代码中 SIP 启动先于主体 try/yield；SipEndpoint.start() 自身负责部分初始化失败后的 libDestroy。学习时应区分进入失败、业务异常和正常关闭。

[llm_client.py](../../services/studio/providers/llm_client.py) 还使用 aclosing(self._reply_chunks(...))：即使中途异常或停止消费，也可以在同一异步作用域内回收生成器及其响应。

## 五、动手与验收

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
