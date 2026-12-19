# 第 14 课｜协议、依赖注入与单元测试

> 第 14 课分为 14A、14B、14C 三次授课。目标：理解 Studio 的模块接口、对象语义，并能独立用替身测试 Python 代码。

## 14A · 类型系统、协议与依赖注入

### 与 JS/TS 的关键差异

| TypeScript | Python |
| --- | --- |
| interface 描述结构，通常编译后消失 | typing.Protocol 支持结构化静态类型检查，注解通常可供运行时查询 |
| 泛型函数/类使用 <T> | TypeVar 与 Generic[T]（Python 3.12 也支持新类型参数语法） |
| 实现接口不必继承，类型由结构决定 | 普通类满足 Protocol 的成员约定即可，默认不要求显式继承 |
| 运行时传入任意 JS 对象仍可能失败 | Python 注解不强制验证调用参数；运行时需要显式验证或契约实现 |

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

输出 True demo、False。FakeConnection 无需继承 Connection。静态检查器可以发现缺失成员或类型不合约；直接运行 Python 时仍由真正的属性访问、调用决定行为。若确需对 Protocol 做 isinstance 检查，需 runtime_checkable 且只检查有限的运行时结构，不能作为完整类型验证。

### 真实接口和组合

打开 [media/connection.py](../../services/studio/media/connection.py)，MediaConnection 声明 connected、trace_fields、异步 rtp_snapshot、异步 close。WebRTCConnection 与 SipCall 可以分别满足这个契约。

[model_clients.py](../../services/studio/providers/model_clients.py) 中 ModelClients 构造函数接收 http、settings，再创建 ASRClient、LLMClient、TTSClient、RendererClient。StudioApp.lifespan 创建共享 HTTP 客户端并将它注入 ModelClients；SessionManager.create 接收 connect 工厂、providers 和 settings。这是组合与依赖注入，测试可以替换连接而无需真实媒体网络。

动手：为一个最小的 MediaConnection 结构编写 fake，实现四个成员；用 Box 构造不同类型的值。阅读 tests/unit/test_session_manager.py 的 SimpleNamespace 与 AsyncMock。

- [ ] 能说明结构类型、注解的静态及运行时边界。
- [ ] 能画出依赖来源并写一个可替换的 fake。

## 14B · 对象语义与特殊方法

### 与 JS/TS 的关键差异

| JS/TS | Python |
| --- | --- |
| 对象 === 按身份比较 | is 比较身份；== 调用 __eq__ 等比较机制 |
| {...obj} 浅复制，structuredClone 支持部分对象图 | copy.copy 浅拷贝；copy.deepcopy 递归复制并处理重复引用，部分资源不适合复制 |
| class static 字段 | 类属性由实例共享查找，实例赋值可能覆盖，修改共享可变对象则影响各实例 |
| constructor / super() | __init__ 初始化；super() 按方法解析顺序访问下一个实现 |
| static 方法 | staticmethod 不接收自动绑定的 self 或 cls；classmethod 接收类，便于替代构造 |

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

JS 输出 A,B false；Python 输出 {'voices': ['A', 'B']} {'voices': ['A']} False True。浅复制继续共享内层列表；deepcopy 能分离普通对象图，但不应拿它复制 HTTP 连接、锁、网络会话等活跃资源。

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

输出 engine Config(name='default') True False、False。classmethod 里的 cls 是实际调用的类，替代构造可以生成子类。__repr__ 主要提供调试字符串；__eq__ 定义值相等，自定义相等的可变对象往往不适合用作哈希键。Studio 的配置采用 dataclass 也会自动生成这些常见方法，替换配置时仍应理解字段所有权。

- [ ] 能预测共享嵌套对象、身份和相等比较结果。
- [ ] 能区分类属性/实例属性、普通方法/classmethod/staticmethod，说明 super 的用途。

## 14C · pytest 与项目实际测试

### 与 JS/TS 的关键差异

Jest/Vitest 的 expect/assertion、beforeEach、vi.fn 与 Python assert、fixture、unittest.mock.Mock/AsyncMock 作用近似。Python 的 async def 必须被运行，使用 AsyncMock 才能得到可等待的调用结果；AsyncMock 还支持 assert_awaited 等检查。pytest 可发现 unittest.TestCase，项目源码现有测试主要使用 unittest.IsolatedAsyncioTestCase，因此无需假设安装 pytest-asyncio。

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

### 编写一个独立测试

将下面示例保存为临时学习目录的 test_fake_connection.py，使用 python -m pytest -q test_fake_connection.py。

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

- [ ] 三个主题完成且各自练习通过，能独立解释与 JS/TS 的关键差异。
- [ ] 能为结构接口编写 fake，用浅/深复制示例说明对象语义。
- [ ] 独立运行至少一个项目测试，并为正常与失败行为编写断言。

下一课：API 与浏览器建连。
