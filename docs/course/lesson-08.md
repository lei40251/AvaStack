# 第 08 课｜装饰器与 dataclass

> 本课目标：理解 `@` 语法与数据类，掌握 `@dataclass(frozen=True)`、`dataclasses.replace`、`@web.middleware`。这是读 Studio 代码的关键门槛，讲清前面多次"先混个脸熟"的概念。

---

## 一、回顾：那些反复出现的 `@`

前七课里，`@` 符号出现过好几次，我们一直"先混个脸熟"：

- `config.py`: `@dataclass(frozen=True)`（第 3、6、7 课提过）
- `app.py`: `@web.middleware`（第 7 课提过）
- `session.py`: `@property`（第 6 课提过）

这节课彻底讲清它们——它们都是**装饰器（decorator）**。理解了装饰器，再读 Studio 代码就没有语法障碍了。

---

## 二、装饰器是什么

装饰器是在定义阶段接收一个函数或类并返回对象的可调用对象。Studio 中最直接的例子是 Session 的 busy 属性（[session.py](../../services/studio/session/session.py#L91-L93)）。

```python
@property
def busy(self):
    return self.turn_task is not None and not self.turn_task.done()
```

调用方通过 `session.busy` 读取状态。property 会调用原来定义的 busy 方法，检查 turn_task 是否存在且尚未完成。因此调用方不需要显式写成 `session.busy()`。其装饰器语法可展开理解为 `busy = property(busy)`。例如真实 Session 没有当前处理任务时，读取 busy 得到 False；有尚未完成的轮次任务时得到 True。

**对照 JS/TS**：这与类的 `get busy() { ... }` 一样，调用方以属性形式读取计算结果。一般的 Python `@decorator` 相当于定义后执行 `func = decorator(func)`。多个装饰器从下向上应用，高阶函数和 HOC 的经验也适用。

如果自行编写函数包装型装饰器，通常用 `*args, **kwargs` 转发参数，并用 functools.wraps 保留被包装函数的名称等元数据；若包装函数含有 async def 且需要捕获其执行前后行为，wrapper 也需 await 原协程。property 展示了改变访问方式这一用法，后面将继续用真实 aiohttp 中间件和数据类展示其他装饰器的作用。

边读边想：如果 turn_task.done() 返回 True，busy 是什么值？如果删除 @property，调用方需要怎样访问？

---

## 三、`@dataclass`：自动生成样板代码

`dataclass` 是 Python 标准库 `dataclasses` 提供的装饰器，用于**简化以数据为主的类的定义**。

没有 `@dataclass` 时，写一个配置类要手动写很多样板代码：

```python
class Settings:
    def __init__(self, port, origin):
        self.port = port
        self.origin = origin

    def __repr__(self):
        return f"Settings(port={self.port}, origin={self.origin})"

    def __eq__(self, other):
        if type(self) is not type(other):
            return NotImplemented
        return self.port == other.port and self.origin == other.origin
```

有了 `@dataclass`，只需声明字段：

```python
from dataclasses import dataclass

@dataclass
class Settings:
    port: int
    origin: str
```

`@dataclass` 自动帮你生成 `__init__`、`__repr__`、`__eq__` 等。

**对照 JS**：JS 里没有直接对应——你写对象字面量 `{port: 29400, origin: ""}` 天然就有数据，不需要生成 `__init__`。如果用 TypeScript，`interface` 或 `type` 声明字段形状，和 Python `port: int` 的类型注解思路接近。可以把 `@dataclass` 理解为"给 Python 的类补上 JS 对象字面量那种'直接写数据就行'的便利"。

看 `config.py` 第 15–16 行：

```python
@dataclass(frozen=True)
class Settings:
    port: int
    origin: str
    ...
```

`Settings` 有几十个字段，如果手写 `__init__` 要列出几十个参数——`@dataclass` 根据类型注解自动生成，这是它在这里的最大价值。

这也解释了第 3 课的疑问：为什么 `port: int` 这种类型注解这么重要？因为 `@dataclass` 会**读取注解**来决定字段和生成代码。

---

## 四、`frozen=True`：不可变数据类

`@dataclass(frozen=True)` 限制实例字段的赋值与删除，称为浅层冻结。以下 Settings 指前面仅包含 port、origin 的独立示例类，不是项目的完整 Settings：

**对照 JS**：与 `Object.freeze(obj)` 的浅冻结思路接近；嵌套可变对象仍可能被修改。你在前端处理不可变数据（如 Redux state）时的思路可以直接迁移。

```python
from dataclasses import dataclass, FrozenInstanceError

@dataclass(frozen=True)
class Settings:
    port: int
    origin: str

s = Settings(port=29400, origin="")
try:
    s.port = 30000
except FrozenInstanceError as error:
    print(type(error).__name__)
```

输出 FrozenInstanceError。

第 3 课讲过为什么要冻结：配置对象被所有会话共享，若能被任意修改会互相影响。项目对这些配置字段采用启动解析、只读使用的策略。

对于默认 eq=True 且 frozen=True 的 dataclass，通常会生成 __hash__；只有参与哈希的字段也可哈希时，实例才能成功作为字典键。比如 list 字段即使在 frozen 实例内也不可哈希。

**示例：dataclass 的 default_factory 如何隔离异步对象**（[services/studio/renderer/reply_stream.py](../../services/studio/renderer/reply_stream.py#L24-L37)）

```python
@dataclass
class RenderedReply:
    trace: object
    pcm: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4))
    rendered: asyncio.Event = field(default_factory=asyncio.Event)
    input_ended: bool = False
    failed: bool = False
    frames: int = 0
    tail: int | None = None
    voiced_slot: int | None = None
    voiced_half: int = 0
```

`field(default_factory=...)` 在每次构造 RenderedReply 时创建独立队列和事件。`lambda` 延迟创建容量为 4 的队列，`asyncio.Event` 则直接作为无参工厂传入。其他字段为每个回复记录结束、失败、帧数和时隙等状态。

接着可以思考：如果两个回复共用同一个 PCM 队列，消费某个回复时会有哪些错误？为什么这里选用工厂？

用以下单独运行的最小数据类验证相同的工厂机制。

```python
from dataclasses import dataclass, field

@dataclass
class Config:
    voices: list[str] = field(default_factory=list)

first = Config()
second = Config()
first.voices.append("A")
print(first.voices, second.voices)
```

输出 ['A'] []。field(default_factory=list) 为每个实例分别创建列表，和第 5 课的可变默认参数问题相关。

---

## 五、`dataclasses.replace`：派生配置

`replace()` 是 `dataclasses` 的函数，作用是**基于一个实例，复制出新实例并覆盖部分字段**。

看 `app.py` 第 5 行导入、第 25 行使用：

```python
from dataclasses import replace

tts_settings["moss"] = replace(
    settings,
    tts_url=settings.tts_moss_url,
    tts_sample_rate=22050,
    tts_speaker="ZH",
)
```

为什么需要它？因为 `Settings` 是 `frozen=True` 的，不能直接改字段。而 MOSS 引擎需要一套"和默认配置基本相同、只有几个字段不同"的配置：

- `tts_url` 换成 MOSS 的地址；
- `tts_sample_rate` 改成 22050；
- `tts_speaker` 改成 "ZH"；
- 其他字段保持不变。

`replace(settings, ...)` 使用更新后的字段构造同类型新实例，通常会重新调用初始化及 __post_init__。原实例的字段绑定不被改变，但嵌套可变对象可能共享。

**对照 JS**：这就是你写 React 时最熟悉的展开语法——`replace(settings, tts_speaker="ZH")` ≈ `{...settings, tts_speaker: "ZH"}`。都是"复制一份、覆盖几个字段、原对象不动"。因为 `frozen=True` 不能改原对象，所以只能派生新对象，这和前端浅层不可变更新思路接近，但 replace 仍构造相同类型的 dataclass，且嵌套可变字段可能共享。

这是"不可变配置"的标准配套操作：不改原对象，而是派生新对象。流程如下：

```
settings（原始配置，frozen 不可改）
        │ replace()
        ▼
新配置（moss）：tts_url / 采样率 / speaker 被覆盖，其余字段原样保留
原 settings 完全不变
```

---

## 六、`@web.middleware`：aiohttp 的中间件装饰器

看 `app.py` 第 42–43 行：

```python
    @web.middleware
    async def protect(self, request, handler):
        if request.path.startswith("/api/"):
            ...
        return await handler(request)
```

`@web.middleware` 是 aiohttp 提供的装饰器，把 `protect` 标记成"中间件"。中间件是**请求处理管道中的一层**——每个 HTTP 请求先经过它，再交给真正的处理函数 `handler`。

`protect` 做的事（第 7 课讲过）：校验 API 请求的 Origin，不符合就抛 403；符合就调用 `handler(request)` 继续处理，并给响应加"禁止缓存"头。

中间件在 `create_app()` 里注册：

```python
application = web.Application(middlewares=[studio.protect], ...)
```

这样所有请求都会先过 `protect` 这一层。这体现了装饰器的另一种用途：**把函数接入框架的处理流程**。

**对照 JS**：`@web.middleware` 和 Koa/Express 的中间件承担类似的职责——都是"请求先过一层处理再交给 handler"。`protect` 里 `await handler(request)` 对应 Koa 的 `await next()`，`raise web.HTTPForbidden` 对应直接返回 403。你在前端写 Node 中间件（如鉴权、日志）的经验可以直接迁移到这里。

---

## 七、装饰器在 Studio 里的三种角色

| 装饰器 | 作用 | 出处 |
| --- | --- | --- |
| `@dataclass(frozen=True)` | 自动生成数据类代码，配置不可变 | `config.py` |
| `@web.middleware` | 把函数接入 aiohttp 请求管道 | `app.py` |
| `@property` | 把方法变成属性访问 | `session.py` |

三种用途正好覆盖装饰器最常见的价值：**省样板代码**、**接入框架流程**、**改变访问方式**。

---

## 八、动手任务

在 Python 交互环境里验证 dataclass 与 replace：

```python
>>> from dataclasses import dataclass, replace
>>> @dataclass(frozen=True)
... class Config:
...     port: int
...     speaker: str
>>> c1 = Config(29400, "中文女")
>>> c1
Config(port=29400, speaker='中文女')
>>> c2 = replace(c1, speaker="ZH")
>>> c2
Config(port=29400, speaker='ZH')
>>> c1
Config(port=29400, speaker='中文女')   # 原对象没变
>>> c1.port = 30000                    # 报错 FrozenInstanceError
```

再打开 `config.py` 第 15 行和 `app.py` 第 5、25 行，对照讲解确认 `@dataclass(frozen=True)` 和 `replace()` 的用法。

---

**读这份代码时的一个提醒**：替换 TTS 的音色配置时，不应把 replace 理解为深拷贝。如果以后给 Settings 增加嵌套可变字段，就必须明确该字段的所有权和更新策略。aiohttp 的 middleware 也使用自身的 handler 参数和返回值约定，不能直接照搬 Express 的 next() API。

## 九、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能说清装饰器本质：`@decorator` 等价于 `func = decorator(func)`；
- [ ] 能说出 `@dataclass` 自动生成了什么；
- [ ] 能解释 `frozen=True` 和 `replace()` 的配合关系；
- [ ] 能说出 `@web.middleware` 和 `@property` 各是什么用途；
- [ ] 完成动手任务。

---

## 十、下一课预告

**第 09 课｜异步编程基础**：理解 `async/await` 与事件循环，这是 Studio 的核心机制。从 `app.py` 的 `lifespan()` 入手，讲清同步与异步的区别。
