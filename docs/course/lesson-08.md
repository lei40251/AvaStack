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

装饰器是"给函数或类加功能"的语法，用 `@` 开头，放在定义上方：

```python
@decorator
def func():
    ...
```

它等价于：

```python
def func():
    ...
func = decorator(func)
```

也就是说，**装饰器是一个接收函数、返回新函数的函数**。`@` 只是把"函数 = 装饰(函数)"这个写法变简洁了。

### 一个直观例子

```python
def log_call(func):
    def wrapper(*args, **kwargs):
        print("调用前")
        result = func(*args, **kwargs)
        print("调用后")
        return result
    return wrapper

@log_call
def add(a, b):
    return a + b

>>> add(1, 2)
调用前
调用后
3
```

`@log_call` 把 `add` 包了一层，调用前后自动打印日志，而 `add` 本身的代码没变。这就是装饰器的价值：**不改原函数，增强它的行为**（日志、鉴权、缓存、计时等）。

要点：

- `wrapper` 是"包装后的函数"，`*args, **kwargs` 接收任意参数（第 5 课学过参数，这里是"通吃所有参数"的写法）；
- `func(*args, **kwargs)` 调用原函数；
- 返回 `wrapper` 替换原函数。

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

`@dataclass` 自动帮你生成 `__init__`、`__repr__`、`__eq__` 等。看 `config.py` 第 15–16 行：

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

`@dataclass(frozen=True)` 让生成的类**不可变**——实例创建后不能改属性：

```python
>>> s = Settings(port=29400, origin="")
>>> s.port = 30000
FrozenInstanceError: cannot assign to field 'port'
```

第 3 课讲过为什么要冻结：配置对象被所有会话共享，若能被任意修改会互相影响。冻结保证了"启动时解析一次，之后只读"。

`frozen=True` 还带来一个副作用：不可变对象的哈希值稳定，可以作为字典的 key（不过项目里主要用它来保证配置安全）。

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

`replace(settings, ...)` 就做了这件事：**复制 settings，覆盖指定的几个字段，返回新实例**。原 `settings` 不受影响。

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

## 九、本课验收标准

- [ ] 能说清装饰器本质：`@decorator` 等价于 `func = decorator(func)`；
- [ ] 能说出 `@dataclass` 自动生成了什么；
- [ ] 能解释 `frozen=True` 和 `replace()` 的配合关系；
- [ ] 能说出 `@web.middleware` 和 `@property` 各是什么用途；
- [ ] 完成动手任务。

---

## 十、下一课预告

**第 09 课｜异步编程基础**：理解 `async/await` 与事件循环，这是 Studio 的核心机制。从 `app.py` 的 `lifespan()` 入手，讲清同步与异步的区别。
