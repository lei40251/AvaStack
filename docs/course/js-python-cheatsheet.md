# JavaScript ↔ Python 对照速查

> 面向前端背景学习者。每学一个 Python 概念，先看它对应的 JS 写法，用已有知识迁移。后续课程会持续补充本表。

---

## 使用说明

你有前端基础，这是学习 Python 的优势——两种语言在核心概念上高度对应。差别主要在**语法形式**和**一些设计取舍**，而非思想。

阅读每课讲义时，先看本表对应章节的 JS 对照，再读 Python 代码，会有"换了个写法"的感觉，而不是从零理解。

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

- JS 只有 `number`，Python 区分 `int` 和 `float`；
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

集合推导式 `{x*2 for x in ...}` 类似 `new Set([...].map(...))`，字典推导式类似 `Object.fromEntries([...].map(...))`。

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
- `*` 强制关键字参数（如 `def f(a, *, b)`）是 Python 特色，JS 无直接对应。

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

几乎一一对应，只是 Python 要把 `self` 写出来。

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
- `finally` 两者语义一致；
- Python 的 `raise ... from None`（隐藏原始异常）JS 无直接对应。

---

## 七、装饰器与 dataclass（对应第 08 课）

| 概念 | JavaScript | Python |
| --- | --- | --- |
| 装饰器 | 无原生（高阶函数/HOC 类比） | `@decorator` |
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

这是 JS 和 Python **几乎一模一样**的部分。你在前端写的 async/await，直接迁移即可。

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

两者的事件循环、微任务调度、await 让出控制权的语义完全一致。**第 9 课对你的难点最小，第 10 课的 TaskGroup 可类比 Promise.all 的增强版（带自动取消）。**

---

## 九、后续课程对照提示

| 课程 | 主题 | JS 类比 |
| --- | --- | --- |
| 第 10 课 | TaskGroup / create_task | `Promise.all` / `Promise.allSettled`，TaskGroup 额外提供"一个失败全组取消" |
| 第 11 课 | asyncio.Queue | 生产者-消费者，类似 JS 的异步队列/流式管道 |
| 第 12 课 | async with / 上下文管理 | `try/finally` 的优雅版，类似 `using`（TS 5.2）或 `with` 资源管理 |
| 第 13 课 | Protocol / 接口 | TypeScript 的 `interface`（结构化类型/鸭子类型） |
| 第 14 课 | aiohttp 路由/中间件 | Express/Koa 中间件，`@web.middleware` ≈ Koa 中间件 |
| 第 17 课 | 帧调度/缓冲 | `requestAnimationFrame` 类似的时序调度 |

每课上完会把新的对照点补充到本表。

---

## 十、最容易踩的 JS → Python 思维差异

1. **没有 `const`，靠全大写约定**：不要找 `const`，看到全大写变量就是常量。
2. **布尔值大写**：`True`/`False`/`None`，不是 `true`/`false`/`null`。
3. **缩进即代码块**：没有 `{}`，靠 4 空格缩进，写错缩进会报错。
4. **`self` 要显式写**：方法第一个参数必须是 `self`，相当于 JS 隐式 `this`。
5. **类型注解不强制**：`x: int = "a"` 不报错，只是提示（比 TS 宽松）。
6. **字典 key 通常加引号**：`{"a": 1}`，JS 对象字面量 key 可省略引号。
7. **`in` 的用法**：`"x" in obj` 在 Python 检查 key，JS 检查原型链属性（语义不同）。
8. **异步基础几乎无缝迁移**：`async/await`、事件循环、`gather`≈`Promise.all`，这部分你最熟。
9. **（第 10 课）协程惰性**：Python 调用 `async def` 函数**不执行**，必须 `await` 或 `create_task`；JS 调用即执行。误用会让 LLM/TTS 任务根本不跑。
10. **（第 10 课）失败即取消**：`TaskGroup` 一个任务失败会取消全组并抛 `ExceptionGroup`；JS `Promise.all` 失败后其他 Promise 仍继续跑。
11. **（第 10 课）CancelledError 不是 Exception**：它继承 `BaseException`，`except Exception` 捕获不到，必须显式 `except asyncio.CancelledError`，否则清理被跳过。
12. **（第 10 课）异常组选择性捕获**：多任务同时失败用 `except* ValueError` 分别处理，对应 JS 的 `Promise.allSettled` 遍历。
13. **（第 10 课）超时取消原任务**：`wait_for(coro, n)` 超时会取消任务；JS `Promise.race` 超时后原 Promise 仍在跑。

> 说明：第 8 条"异步无缝迁移"仅适用于基础语法。第 10 课起的任务调度、取消、异常语义与 JS 有实质差异，见第 9–13 条及 `lesson-10.md` 的「与 JS/TS 的关键差异」小节。
