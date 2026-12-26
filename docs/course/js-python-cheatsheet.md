# JavaScript ↔ Python 对照速查

> 面向前端背景学习者。每学一个 Python 概念，先看它对应的 JS 写法，用已有知识迁移。后续课程会持续补充本表。

---

## 使用说明

快速跳转：[Python 语法糖与 JS 对照](#python-sugar) · [第 10 课独立验收](lesson-10.md#final-check)

你有前端基础，这是学习 Python 的优势——两种语言有许多可迁移的核心概念，也有重要的执行时机、对象语义、类型与异常行为差异。

阅读每课讲义时，先看本表对应章节的 JS 对照，再读 Python 代码，结合讲义中的输出预测、语义差异和 Studio 易错点进行验证。

---

## 一、变量与常量（对应第 02 课）

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 变量 | `let x = 10` | `x = 10` |
| 常量 | `const MAX = 32` | `MAX = 32`（靠全大写约定，非强制） |
| 类型注解 | `let x: number = 10`（TS） | `x: int = 10`（运行时不强制） |

关键差异：

- Python 赋值不需要 `let`/`const` 关键字，直接 `x = 10`；
- Python 常量靠**全大写命名**约定（JS 靠 `const`），Python 没有强制常量；
- Python 的类型注解类似 TS，但**运行时不检查**，只是提示。

---

## 二、数据类型（对应第 03 课）

| 类型 | JavaScript | Python |
| --- | --- | --- |
| 整数 | `number` | `int` |
| 浮点 | `number` | `float` |
| 字符串 | `string` | `str` |
| 布尔 | `boolean`（`true`/`false`） | `bool`（`True`/`False`） |
| 空值 | `null` / `undefined` | `None` |
| 路径 | 字符串拼接 | `Path` 对象，`/` 拼接 |
| 联合类型 | `string \| null`（TS） | `str \| None` |

关键差异：

- JS 的 Number 是双精度浮点数，另有 BigInt；Python 区分任意精度 int 与 float；
- 布尔值首字母大写：`True`/`False`（JS 是小写）；
- `None` 相当于 JS 的 `null`，但写法不同；
- `str | None` 类似 TS 的 `string | null`。

---

## 三、容器（对应第 04 课）

| 容器 | JavaScript | Python |
| --- | --- | --- |
| 列表/数组 | `[1, 2, 3]` | `[1, 2, 3]`（list） |
| 字典/对象 | `{a: 1, b: 2}` | `{"a": 1, "b": 2}`（dict） |
| 集合 | `new Set([1, 2])` | `{1, 2}`（set） |
| 元组 | 无直接对应（可用 `Object.freeze([])`） | `(1, 2)`（tuple，不可改） |
| 长度 | `arr.length` | `len(arr)` |
| 追加 | `arr.push(x)` | `arr.append(x)` |
| 按键取值 | `obj["melo"]` / `obj.melo` | `d["melo"]` |
| 成员判断 | `"x" in obj` / `arr.includes()` | `"x" in d` |
| 遍历 | `for (const x of arr)` | `for x in arr:` |
| 遍历键值 | `Object.entries(obj)` | `d.items()` |

推导式是 Python 特色，类似 JS 的数组方法链：

```python
[x * 2 for x in [1, 2, 3]]      # → [2, 4, 6]
```

```javascript
[1, 2, 3].map(x => x * 2)       // → [2, 4, 6]
```

集合推导式 `{x*2 for x in ...}` 类似 `new Set([...].map(...))`，字典推导式类似 `Object.fromEntries([...].map(...))`。Python dict 的键必须可哈希；空 set 写 set()；集合不保证迭代顺序。列表切片通常创建浅副本，负索引从末尾访问。

---

## 四、函数（对应第 05 课）

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 定义 | `function add(a, b) {}` | `def add(a, b):` |
| 箭头函数 | `const add = (a, b) => {}` | 无箭头语法，用 `def` 或 `lambda` |
| 默认参数 | `function f(a = 1) {}` | `def f(a=1):` |
| 关键字参数 | 无（靠对象传参模拟） | `f(a=1, b=2)` 原生支持 |
| 剩余参数 | `...args` | `*args`（位置）、`**kwargs`（关键字） |
| 返回值 | `return x` | `return x` |

关键差异：

- Python 用缩进表示代码块，JS 用花括号；
- Python 有原生关键字参数，JS 通常传对象 `{a: 1, b: 2}` 模拟；
- `*args` ≈ JS 的 `...args`，`**kwargs` ≈ JS 的展开对象 `...obj`；
- `*` 强制关键字参数（如 `def f(a, *, b)`）是 Python 特色，JS 无直接对应。默认参数值在函数定义时求值一次，不能随意使用可变默认参数；闭包重绑外层名称用 nonlocal。

---

## 五、类与对象（对应第 06 课）

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 定义类 | `class Foo {}` | `class Foo:` |
| 构造 | `constructor(x) { this.x = x }` | `def __init__(self, x): self.x = x` |
| 指代自身 | `this` | `self` |
| 实例属性 | `this.x = x` | `self.x = x` |
| 方法 | `method() {}` | `def method(self):` |
| 属性 getter | `get x() {}` | `@property def x(self):` |
| 创建对象 | `new Foo(x)` | `Foo(x)`（无 `new`） |

**`self` ≈ `this`**：都是"当前对象"的引用。区别是 Python 要求把 `self` 显式写成方法的第一个参数，JS 的 `this` 是隐式的。

```javascript
class Session {
  constructor(id) { this.id = id }
  close() { this.closed = true }
}
```

```python
class Session:
    def __init__(self, sid):
        self.id = sid
    def close(self):
        self.closed = True
```

通过实例取得 Python 方法时会自动绑定 self；JS 的普通方法 this 依调用方式确定。类属性和可变实例状态也有区别。

---

## 六、控制流与异常（对应第 07 课）

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 条件 | `if (x) {} else if {} else {}` | `if x: ... elif: ... else:` |
| 逻辑 | `&&` / `\|\|` / `!` | `and` / `or` / `not` |
| 抛异常 | `throw new Error("x")` | `raise ValueError("x")` |
| 捕获 | `try {} catch (e) {}` | `try: ... except Exception as e:` |
| 清理 | `finally {}` | `finally:` |

关键差异：

- Python 用单词 `and`/`or`/`not`，JS 用符号 `&&`/`||`/`!`；
- `except ValueError as error` ≈ `catch (error)`，但 Python 可以指定捕获的异常类型；
- `finally` 都用于退出路径清理，但清理代码自身仍可能失败；
- Python 的 `raise ... from None` 抑制 traceback 中默认显示的异常上下文；`raise ... from error` 显式关联异常原因。

---

## 七、装饰器与 dataclass（对应第 08 课）

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 装饰器 | 可用高阶函数/HOC 类比；JS/TS 装饰器机制与 Python 不同 | `@decorator` |
| 数据类 | 对象字面量 / TS `interface` | `@dataclass` |
| 不可变 | `Object.freeze()` | `@dataclass(frozen=True)` |
| 派生副本 | `{...obj, x: 1}` | `replace(obj, x=1)` |

装饰器 ≈ 高阶函数：

```javascript
function logCall(fn) {
  return (...args) => { console.log("before"); return fn(...args) }
}
const add = logCall((a, b) => a + b)
```

```python
def log_call(func):
    def wrapper(*args, **kwargs):
        print("before")
        return func(*args, **kwargs)
    return wrapper

@log_call
def add(a, b): return a + b
```

`replace(obj, x=1)` ≈ JS 的对象展开 `{...obj, x: 1}`——都是"复制一份、覆盖几个字段、原对象不变"。

---

## 八、异步编程（对应第 09 课）—— 你的最大优势

async/await 语法便于迁移，但协程启动时机、等待让出、取消与错误传播存在重要差异。

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 异步函数 | `async function f() {}` | `async def f():` |
| 等待 | `await promise` | `await coroutine` |
| 并发全部 | `Promise.all([...])` | `asyncio.gather(...)` |
| 顶层启动 | 浏览器/Node 自动 | `asyncio.run(main())` |
| 延迟 | `await new Promise(r => setTimeout(r, 1000))` | `await asyncio.sleep(1)` |

对照代码：

```javascript
async function task(n) {
  await new Promise(r => setTimeout(r, 1000))
  return n
}
const result = await Promise.all([task(1), task(2), task(3)])
// 约 1 秒完成
```

```python
async def task(n):
    await asyncio.sleep(1)
    return n

result = await asyncio.gather(task(1), task(2), task(3))
# 约 1 秒完成
```

JS 调用 async 函数会立即执行到首次 await；Python 调用 async def 创建协程对象。await 裸协程或已完成任务不一定让出事件循环。Promise.all 与 gather 的正常结果排序相似，TaskGroup 另提供结构化生命周期。

---

## 九、后续课程对照速查（第 10–22 课）

| 课程 | JS/TS 熟悉的概念 | Python 关键语义及易错点 |
| --- | --- | --- |
| [10](lesson-10.md) 并发任务 | Promise.all、AbortController、Promise.race | Coroutine 尚未启动；Task 调度；TaskGroup 请求取消兄弟任务并等待清理；会话级 ASR 的 timeout(None) 到 EOF 后重设截止时间；Turn 的 Future 独立 |
| [11](lesson-11.md) 生成器 | function*、for await...of、ReadableStream | next 结束抛 StopIteration；async generator 用 async for；有界 Queue 的 put 背压，显式结束哨兵 |
| [12](lesson-12.md) 生命周期 | try/finally、资源释放 API | with/async with 负责进入和退出，aclosing 显式关闭异步生成器 |
| [13A](lesson-13.md) 线程进程 | Event Loop、Worker、child_process | 线程共享对象；进程隔离并通信；spawn 需要入口保护 |
| [13B](lesson-13.md) GIL | Worker 独立运行环境 | 常规 CPython GIL 限制纯 Python 线程并行；原生代码可释放 GIL；to_thread 取消等待不等于线程立即停止 |
| [13C](lesson-13.md) 内存 | 追踪式 GC | CPython 引用计数与循环 GC；对象释放和 RSS/GPU 内存变化有区别 |
| [14A](lesson-14.md) 接口 | interface、泛型 | Protocol、Generic/TypeVar；注解不自动检查调用 |
| [14B](lesson-14.md) 对象 | ===、spread、static、super | is/==、浅拷贝与深拷贝、类属性共享、classmethod/staticmethod |
| [14C](lesson-14.md) 测试 | Jest/Vitest、mock | pytest fixture、unittest、AsyncMock 检查 await |
| [15](lesson-15.md) API | fetch、JSON、TypeScript interface | aiohttp 服务端 Request 与客户端 Response 区分；TypedDict 不验证外部数据 |
| [16](lesson-16.md) 状态 | Promise、AbortSignal、异步锁 | 每个 Turn 的 Future 不能重复结算，Session 级 Queue/None 控制 ASR 输入生命周期；Event、Lock、Semaphore；shield 防止等待者取消共享任务 |
| [17](lesson-17.md) 二进制 | Uint8Array、subarray、TextDecoder | bytes 不可变、bytearray 可变、memoryview 共享缓冲；网络块未必是字符或样本边界 |
| [18A](lesson-18.md) NumPy | TypedArray、ImageData | shape、dtype、广播、基本切片视图、溢出处理 |
| [18B](lesson-18.md) 素材 | path、Blob、Canvas | pathlib.Path、压缩字节与解码后的数组；同步 I/O 阻塞边界 |
| [18C](lesson-18.md) 帧调度 | performance.now、媒体时钟 | monotonic/perf_counter 为秒，采样时钟、PTS、时隙与缓冲 |
| [19](lesson-19.md) RTP | DataView、32 位位运算 | struct 网络字节序、显式边界检查、任意精度 int 的掩码 |
| [20](lesson-20.md) SIP | 事件回调、Promise | 同步回调调用协程不执行，正确线程及事件循环内调度；连接共享契约 |
| [21](lesson-21.md) 工程 | npm、DevTools | venv/pip、requirements/pyproject、logging、pdb、cProfile、tracemalloc |
| [22](lesson-22.md) 改造 | 全流程工程开发 | 检查执行时机、对象语义、资源所有权、失败路径及验证证据 |

---

### 第 11 课随堂易错点

| 场景 | JS / TS | Python |
| --- | --- | --- |
| 取下一项 | `it.next()` 返回含 `done` 的对象 | `next(it)` 直接返回值，结束时抛出 `StopIteration` |
| 异步取项 | `for await (const x of stream)` | `async for x in stream`，循环体执行完才请求下一项 |
| 取空队列 | 空数组 `shift()` 返回 `undefined` | `await q.get()` 等待数据，取到约定的 `None` 才退出消费循环 |
| 赋值并判断 | `(x = await get()) !== null` | `(x := await q.get()) is not None`，保留空字符串和 0 |
| 异步回调 | `fn(data)` 已开始执行异步函数体 | 调用协程函数只得到协程对象，使用 `await fn(data)` 执行并等待完成 |

参见[第 11 课课堂记录](lesson-11.md#class-notes)中的分句、播放耗时和背压推演。

## 十、最容易踩的 JS → Python 思维差异

1. 大写常量名称是约定；if/for 不创建独立块级作用域。
2. 空 list/dict 在 Python 中是假值；None、缺失键、空字符串和 0 应根据语义区分。
3. Python 的 int 可任意精度；str 与 bytes 是不同数据类型，len 对字符串计码位、对 bytes 计字节。
4. 字典缺失键与列表越界可抛异常；负索引可从末尾访问。
5. 默认参数在定义时求值；可变默认值可能导致不同调用共享状态。
6. 绑定方法的 self、类属性、浅拷贝、冻结对象与 JS 类比时尤其关注共享引用。
7. 类型注解和 TypedDict 不自动验证输入；Python except 可选择异常类型。
8. 直接调用协程函数不会执行，await 裸协程也不保证让出事件循环。
9. [B 失败后，谁取消 C、谁等待 C？](lesson-12.md#gather-cancellation) `return_exceptions` 意为“把异常当作结果返回”。B 抛出普通异常时，默认 `gather` 像 `Promise.all` 一样立即传播异常，设为 `True` 则像 `Promise.allSettled` 一样等全部完成、收集结果。两者都不会因此取消 C。`TaskGroup` 会请求取消 C 并等待清理。
10. CancelledError 是 BaseException；finally 仍可清理。取消等待线程不保证线程停止。
11. 异常组需按 except* 拆分；超时和 shield 会改变取消传播路径。
12. 有界队列用于背压；异步生成器需要正确完成或关闭。

各课讲义在讲解具体概念时穿插了更详细的 JS/Python 对照示例。随实际学习记录新发现的易错点并补充到本表。

<a id="python-sugar"></a>
## 十一、Python 语法糖与 JS 对照

这里把常见简写、惯用写法和容易混淆的语法放在一起。读代码时先看符号出现的位置，再判断它做了什么。

### 1. 用一行表达选择、比较和格式化

| 意图 | JavaScript | Python | 容易误读的地方 |
| --- | --- | --- | --- |
| 条件表达式 | `ok ? "成功" : "失败"` | `"成功" if ok else "失败"` | 真值分支写在条件前面，只计算选中的分支 |
| 区间判断 | `0 <= x && x < 10` | `0 <= x < 10` | Python 链式比较只求值一次中间表达式。JS 照抄会把第一次比较的布尔值拿去比较 |
| 空值兜底 | `x ?? 3` | `x if x is not None else 3` | `x or 3` 会替换 0、空字符串、空列表等假值 |
| 字典缺键兜底 | `Object.hasOwn(d, "n") ? d.n : 3` | `d.get("n", 3)` | 键存在且值为 `None` 时仍返回 `None`。默认值表达式会先求值 |
| 保留两位小数 | `seconds.toFixed(2) + "s"` | `f"{seconds:.2f}s"` | 冒号后是格式说明，结果为字符串 |
| 调试变量 | `console.log({name})` | `print(f"{name=}")` | Python 会打印表达式名和它的值，如 `name='LLM'` |
| 赋值并判断 | `while ((chunk = read()))` | `while chunk := read():` | `:=` 会绑定变量并返回该值。遇到空字符串也会退出 |

**队列中的 0 也是有效数据时**，明确判断结束标记。括号决定赋给变量的是数据还是布尔值。

```python
while (chunk := await queue.get()) is not None:
    consume(chunk)
```

### 2. 解包、收集与展开

| 用法 | JavaScript | Python |
| --- | --- | --- |
| 交换变量 | `[a, b] = [b, a]` | `a, b = b, a` |
| 取首项和剩余项 | `const [first, ...rest] = xs` | `first, *rest = xs` |
| 取首尾及中间部分 | `xs[0], xs.slice(1, -1), xs.at(-1)` 分别取值 | `first, *middle, last = xs` |
| 合并列表 | `[...a, ...b]` | `[*a, *b]` |
| 合并字典 | `{...a, ...b}` | `{**a, **b}`，同名键以后者为准 |
| 传递位置参数 | `fn(...args)` | `fn(*args)` |
| 收集位置参数 | `function fn(...args) {}` | `def fn(*args): ...`，得到元组 |

Python 解包会检查元素数量。`a, b = [1]` 抛出 `ValueError`，JS 的第二个变量会得到 `undefined`。Python 直接解包字典得到键，按名称取值要用 `d["name"]`。

```python
def start(name, /, *, delay=1, **options):
    return name, delay, options

config = {"delay": 2, "voice": "zh"}
start("TTS", **config)  # ('TTS', 2, {'voice': 'zh'})
```

- 定义时，`/` 左侧只接受位置参数，单独的 `*` 后面只接受关键字参数。`**options` 收集其余关键字参数。
- 调用时，`**config` 将字典展开成命名参数。JS 的 `start("TTS", config)` 会传入一个完整对象。Python 若同时写 `delay=1, **config`，重复传参会抛出 `TypeError`。

### 3. 推导式、切片和迭代

以 Studio 的事件记录为例，先看展开写法，再看简写。

```python
sent = set()
for event in trace.events:
    sent.add(event["stage"])

sent = {event["stage"] for event in trace.events}
required = {"media.audio_first_frame", "media.video_first_frame"}
if not required <= sent:
    raise ProviderError("media_sender_inactive")
```

这里的 `<=` 表示子集关系。只要缺任意一个必需事件，检查就会失败。JS 可写成 `const sent = new Set(events.map(e => e.stage))`，再用 `required.every(x => sent.has(x))` 检查数组中的必需项。

| Python | JS 近似写法 | 结果 |
| --- | --- | --- |
| `[x * 2 for x in xs if x > 0]` | `xs.filter(x => x > 0).map(x => x * 2)` | 新列表，Python 在一次遍历里逐项筛选和转换 |
| `{x.id: x for x in xs}` | `new Map(xs.map(x => [x.id, x]))` | 字典，重复键保留最后的值 |
| `{x.id for x in xs}` | `new Set(xs.map(x => x.id))` | 集合，自动去重。空集合用 `set()`，`{}` 是空字典 |
| `(x * 2 for x in xs)` | 生成器函数中逐项 `yield x * 2` | 惰性生成器，消费完后再次遍历为空 |
| `xs[-1]`、`xs[1:4]` | `xs.at(-1)`、`xs.slice(1, 4)` | 末项、左闭右开切片。空列表取末项会抛 `IndexError` |
| `xs[::2]`、`xs[::-1]` | `xs.filter((_, i) => i % 2 === 0)`、`[...xs].reverse()` | 每隔一项取值、反序复制，原列表不变 |
| `for i, x in enumerate(xs):` | `for (const [i, x] of xs.entries())` | 同时取得索引和值 |
| `for a, b in zip(xs, ys):` | 按索引配对遍历两个数组 | 默认到较短一方结束。要求等长可用 `strict=True` |

### 4. 第 10 课容易写错的语法

| 写法 | 怎么读 |
| --- | --- |
| `group.create_task(self.work("LLM", 3))` | 先用业务参数创建协程，再交给任务组。JS 调用 async 函数时就开始执行 |
| `await asyncio.gather(*jobs)` | 将可迭代对象中的多个 awaitable 展开传入。JS 的 `Promise.all(jobs)` 直接接收可迭代对象 |
| `async with asyncio.timeout(5):` | 冒号和缩进划定超时范围。把 `try` 放在函数体内、作用域外，才能在退出后捕获 `TimeoutError` |
| `except* ValueError as e:` | 星号属于异常组匹配语法。多个分支可分别处理匹配项，直接成员可通过 `e.exceptions` 遍历 |
| `except asyncio.CancelledError:` 后写 `raise` | 清理后重新抛出当前异常，类似 JS 的 `catch (err) { throw err }`。省略 `raise` 可能让任务正常返回 |

**缩进决定异常捕获范围。** 在 `async def run()` 外层包一层 `try`，只能保护执行函数定义时的操作。要捕获运行中的异常，可在函数内部包住对应操作，或在调用方用 `try` 包住 `await run()`。
