# 第 14 课｜协议、依赖注入与单元测试

> 第 14 课分为 14A、14B、14C 三次授课。目标：理解 Studio 的模块接口、对象语义，并能独立用替身测试 Python 代码。

## 14A · 类型系统、协议与依赖注入

TypeScript 的 interface 描述结构、编译后通常消失，而 Python 的 typing.Protocol 既支持结构化静态类型检查，注解通常又能在运行时查询。它和 TS interface 类似，不要求显式继承：普通类只要具备约定的成员就满足 Protocol，类型由结构决定。泛型方面，TS 用 `<T>`，Python 用 TypeVar 与 Generic[T]（3.12 也支持新的类型参数语法）。可以写成下面这样：

```typescript
interface Connection {
  connected: boolean
  close(): Promise<void>
}
function ready(conn: Connection): boolean {
  return conn.connected
}
class Box<T> {
  constructor(public value: T) {}
}
```

对应的 Python 版本用 Protocol 声明连接接口，用 Generic 声明泛型 Box：

```python
from typing import Protocol, Generic, TypeVar
import asyncio

class Connection(Protocol):
    @property
    def connected(self) -> bool: ...

    async def close(self) -> None: ...

class FakeConnection:
    def __init__(self):
        self.connected = True

    async def close(self):
        self.connected = False

def ready(conn: Connection) -> bool:
    return conn.connected

T = TypeVar("T")

class Box(Generic[T]):
    def __init__(self, value: T):
        self.value = value

async def main():
    conn = FakeConnection()
    box = Box[str]("demo")
    print(ready(conn), box.value)
    await conn.close()
    print(ready(conn))

asyncio.run(main())
```

输出 True demo、False。FakeConnection 无需继承 Connection。静态检查器可以发现缺失成员或类型不合约，但直接运行 Python 时仍由真正的属性访问和调用决定行为——注解不会强制验证传入的参数，运行时需要显式验证或契约实现。若确需对 Protocol 做 isinstance 检查，要加 runtime_checkable，且它只检查有限的运行时结构，不能当作完整类型验证。

### Protocol 与依赖注入

**示例：Protocol 如何约束共同的媒体连接接口**（[services/studio/media/connection.py](../../services/studio/media/connection.py#L6-L17)）

```python
class MediaConnection(Protocol):
    @property
    def connected(self) -> bool: ...

    def trace_fields(self) -> dict: ...

    async def rtp_snapshot(self) -> list[dict]: ...

    async def close(self) -> None: ...
```

Protocol 表达结构化接口，连接对象需具备可读取的 connected 属性、诊断字段，以及两个异步操作。`...` 代表方法接口声明；Session 可以依赖此契约，由 WebRTC 或 SIP 提供实际实现。与 TS interface 类似，这里主要由类型检查和调用方约定保证。这里值得留意替身只提供同步 close() 的情况：契约要求的是异步 close，实际 `await connection.close()` 时会因返回对象不可等待而报错。

打开 [media/connection.py](../../services/studio/media/connection.py)，MediaConnection 声明 connected、trace_fields、异步 rtp_snapshot、异步 close。WebRTCConnection 与 SipCall 可以分别满足这个契约。

[model_clients.py](../../services/studio/providers/model_clients.py) 中 ModelClients 构造函数接收 http、settings，再创建 ASRClient、LLMClient、TTSClient、RendererClient。StudioApp.lifespan 创建共享 HTTP 客户端并将它注入 ModelClients；SessionManager.create 接收 connect 工厂、providers 和 settings。这是组合与依赖注入，测试可以替换连接而无需真实媒体网络。

**示例：依赖注入如何组合模型客户端**（[services/studio/providers/model_clients.py](../../services/studio/providers/model_clients.py#L9-L20)）

```python
class ModelClients:
    """一组模型客户端，按语音引擎创建，供多个会话复用。"""

    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        self.asr = ASRClient(http, settings)
        self.llm = LLMClient(http, settings)
        self.tts = TTSClient(http, settings)
        self.renderer = RendererClient(http, settings)
```

构造函数接收已有 HTTP 连接池与配置，同一组对象被注入四个 Provider。组合后的实例提供 `.asr`、`.llm`、`.tts` 和 `.renderer`，具体调用方可以通过同一对象获得这些服务。若希望测试 LLM 而不请求真实模型，可以从注入的 http 这一层提供替身，让四个客户端都走同一个假传输；也可以在更靠上的客户端层替换，取决于测试想覆盖到哪一层。

动手：为一个最小的 MediaConnection 结构编写 fake，实现四个成员；用 Box 构造不同类型的值。阅读 tests/unit/test_session_manager.py 的 SimpleNamespace 与 AsyncMock。

- [ ] 能说明结构类型、注解的静态及运行时边界。
- [ ] 能画出依赖来源并写一个可替换的 fake。

## 14B · 对象语义与特殊方法

JS 里 `===` 按身份比较对象，Python 中 `is` 比较身份，而 `==` 会调用 `__eq__` 等比较机制。复制方面，`{...obj}` 是浅复制、structuredClone 只能处理部分对象图；Python 的 `copy.copy` 做浅拷贝，`copy.deepcopy` 则递归复制并处理重复引用，但 HTTP 连接、锁、网络会话这类活跃资源不适合复制。先看一个小例子：

```javascript
const a = {voices: ['A']}
const b = {...a}
b.voices.push('B')
console.log(a.voices.join(','), a === b)
```

```python
import copy

a = {"voices": ["A"]}
b = copy.copy(a)
c = copy.deepcopy(a)
b["voices"].append("B")
print(a, c, a is b, a == b)
```

JS 输出 A,B false；Python 输出 {'voices': ['A', 'B']} {'voices': ['A']} False True。浅复制继续共享内层列表；deepcopy 能分离普通对象图，但不应拿它复制活跃资源。

类成员上，JS 的 class static 字段在 Python 里对应类属性：由实例共享查找，实例赋值可能覆盖，而修改共享的可变对象则影响各实例。构造与继承方面，TS/JS 的 constructor / super() 对应 `__init__` 初始化与 `super()` 按方法解析顺序访问下一个实现。方法上，Python 的 `staticmethod` 不接收自动绑定的 self 或 cls，`classmethod` 则接收类，便于实现替代构造。这些关系可以在下面的例子里看到：

```python
class Config:
    kind = "base"

    def __init__(self, name):
        self.name = name

    @classmethod
    def default(cls):
        return cls("default")

    @staticmethod
    def valid(name):
        return bool(name.strip())

    def __repr__(self):
        return f"Config(name={self.name!r})"

    def __eq__(self, other):
        if type(self) is not type(other):
            return NotImplemented
        return self.name == other.name

class EngineConfig(Config):
    kind = "engine"

    def __init__(self, name):
        super().__init__(name)

first = EngineConfig.default()
second = EngineConfig("default")
print(first.kind, repr(first), first == second, first is second)
print(EngineConfig.valid(" "))
```

输出 engine Config(name='default') True False、False。classmethod 里的 cls 是实际调用的类，替代构造可以生成子类。`__repr__` 主要提供调试字符串；`__eq__` 定义值相等，自定义相等的可变对象往往不适合用作哈希键。Studio 的配置采用 dataclass 也会自动生成这些常见方法，替换配置时仍应理解字段所有权。

**示例：Python 特殊方法如何支持会话成员查询**（[services/studio/session/session_manager.py](../../services/studio/session/session_manager.py#L39-L46)）

```python
def get(self, identifier):
    if identifier not in self._closing:
        return self._sessions.get(identifier)

def __contains__(self, identifier):
    # 正在写入最后一轮诊断的会话仍占用名额，暂不能下载归档。
    return identifier in self._sessions
```

`get()` 只返回未处于关闭过程的会话，关闭中则隐式返回 None。`__contains__` 是 `identifier in manager` 的实现，直接检查仍占用容量的会话字典。两个操作用于不同业务判断：当会话发起关闭但尚未释放时，`manager.get(id)` 返回 None，而 `id in manager` 仍为真。

- [ ] 能预测共享嵌套对象、身份和相等比较结果。
- [ ] 能区分类属性/实例属性、普通方法/classmethod/staticmethod，说明 super 的用途。

## 14C · pytest 与项目实际测试

### 环境准备

仓库根目录使用项目兼容的 Python 3.12 环境。已有 .venv 时可激活它；若需要重建，先核对项目 README 和 services/studio/requirements/base.txt。以下为 WSL/Bash 命令，Windows 对应激活脚本在 Scripts 目录。

```bash
source .venv/bin/activate
python --version
python -m pip --version
python -m pytest --version
PYTHONPATH=services:tests/unit python -m unittest test_model_clients
PYTHONPATH=services:tests/unit python -m pytest -q tests/unit/test_model_clients.py
```

若环境没有 pytest，可以继续使用仓库文档的 unittest 命令；学习 pytest 时在学习环境中安装。上述模型客户端测试使用 aiohttp TestServer 模拟 ASR、LLM、TTS，无需实际模型。

### 测试用例、断言与清理

从 Jest/Vitest 转过来，expect/assertion、beforeEach、vi.fn 分别对应 Python 的 assert、fixture 和 unittest.mock 的 Mock/AsyncMock，作用近似。Python 的 async def 必须被运行，配合 AsyncMock 才能得到可等待的调用结果，它还支持 assert_awaited 等检查。pytest 可以发现 unittest.TestCase，而项目现有测试主要使用 unittest.IsolatedAsyncioTestCase，因此无需假设安装 pytest-asyncio。

**示例：已有测试如何验证共享清理和容量回收**（[tests/unit/test_session_manager.py](../../tests/unit/test_session_manager.py#L58-L79)）

```python
async def test_limit_isolation_reuse_and_shutdown(self):
    first = self.create(video=False)
    second = self.create()
    self.assertNotEqual(first.id, second.id)
    self.assertIsNot(first.audio_input.resampler, second.audio_input.resampler)
    first.audio_input.asr_audio_queue.put_nowait(b"first")
    self.assertTrue(second.audio_input.asr_audio_queue.empty())
    self.assertIsNot(first.echo, second.echo)
    factory = Mock()
    with self.assertRaises(SessionLimitReached):
        self.manager.create(factory, None, self.settings)
    factory.assert_not_called()
    await asyncio.gather(self.manager.close(first.id), self.manager.close(first.id))
    first.connection.close.assert_awaited_once()
    self.assertIsNone(self.manager.get(first.id))
    self.assertIs(self.manager.get(second.id), second)
    second.connection.close.assert_not_awaited()
    third = self.create()
    await self.manager.close_all()
    for call in (second, third):
        call.connection.close.assert_awaited_once()
        self.assertIsNone(self.manager.get(call.id))
```

该异步测试使用真实 SessionManager 和连接替身，首先创建两个会话验证隔离，尝试超出容量时断言工厂未被调用；再并发关闭同一会话，断言 close 只被 await 一次。最后创建新会话并关闭所有会话，确认容量确实回收。`pytest` 可以发现 unittest 风格的测试。这里可以留意：若把第 62 行两次 close 改成关闭不同会话，原先"close 只被 await 一次"和"另一个会话保持未关闭"的断言就不再成立，测试要随之调整。

将下面示例保存为临时学习目录的 test_fake_connection.py，使用 python -m pytest -q test_fake_connection.py。

下面这个独立实验用于验证 pytest fixture 的生命周期，以及真实测试中常用的 AsyncMock。

```python
import asyncio
from unittest.mock import AsyncMock
import pytest

class Manager:
    def __init__(self, conn):
        self.conn = conn

    async def close(self):
        await self.conn.close()

@pytest.fixture
def fake_connection():
    return AsyncMock()

def test_close(fake_connection):
    asyncio.run(Manager(fake_connection).close())
    fake_connection.close.assert_awaited_once()

def test_close_error(fake_connection):
    fake_connection.close.side_effect = RuntimeError("failed")
    with pytest.raises(RuntimeError, match="failed"):
        asyncio.run(Manager(fake_connection).close())
```

预期 2 passed。fixture 默认每个测试分别创建对象，避免跨测试共享调用状态。正常路径验证 close 确实被 await；错误路径验证异常能够传播。异步测试代码也可以用 IsolatedAsyncioTestCase 保持与仓库一致。

读 [test_model_clients.py](../../tests/unit/test_model_clients.py)，找到 TestServer、fake WebSocket / SSE / TTS 响应、patch.dict 环境变量和测试断言；读 [test_session_manager.py](../../tests/unit/test_session_manager.py)，观察容量、连接替身与 addAsyncCleanup 的用途。

### 本课总验收

- [ ] 三个主题完成且各自练习通过，能独立解释各主题中 Python 与 JS/TS 对应概念的差异。
- [ ] 能为结构接口编写 fake，用浅/深复制示例说明对象语义。
- [ ] 独立运行至少一个项目测试，并为正常与失败行为编写断言。

下一课：API 与浏览器建连。
