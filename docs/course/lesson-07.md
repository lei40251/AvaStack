# 第 07 课｜控制流与异常

> 本课目标：掌握 `if/else`、`raise`、`try/except/finally`，用 `app.py` 的 `protect()`、`get_session()`、`start_recording()` 理解服务的防御式写法。这是阶段二（Python 基础）的收官课。

---

## 一、回顾：阶段二走到这里

前六课：变量、类型、容器、函数、类与对象。这节课补上最后一块基础——**控制流**（决定代码执行顺序）和**异常**（处理出错情况）。

学完这课，Python 基础部分就完整了，下一课进入阶段三的进阶机制（装饰器、异步、并发）。

控制流你已经用过很多次了——`if settings.tts_moss_url:` 就是条件判断。这节课系统梳理，并重点讲异常处理。

---

## 二、条件语句 if / elif / else

```python
if 条件1:
    ...
elif 条件2:
    ...
else:
    ...
```

- `if` 条件为真时执行；
- `elif` 是"否则如果"，可有多个；
- `else` 是以上都不满足时执行；
- 靠缩进表示归属。

**对照 JS**：`if/elif/else` 就是 JS 的 `if/else if/else`（Python 把 `else if` 缩写成 `elif`）。逻辑运算符是**单词**而非符号：Python 用 `and`/`or`/`not`，JS 用 `&&`/`||`/`!`。所以 `if origin and origin not in (...)` 相当于 JS 的 `if (origin && !list.includes(origin))`。

看 `app.py` 第 44–52 行的真实代码：

```python
if request.path.startswith("/api/"):
    origin = request.headers.get("Origin")
    local = {f"http://localhost:{self.settings.port}", f"http://127.0.0.1:{self.settings.port}"}
    if origin and origin not in (local | {self.settings.origin}):
        raise web.HTTPForbidden(text="Origin 不匹配")
    response = await handler(request)
    response.headers["Cache-Control"] = "no-store"
    return response
return await handler(request)
```

这里嵌套了两个 `if`：外层判断"是不是 API 请求"，内层校验 Origin 是否在允许列表。

**条件的组成**：

- 比较运算：`==`、`!=`、`>`、`<`、`in`、`not in`；
- 逻辑运算：`and`、`or`、`not`。

`origin and origin not in (...)` 意思是"origin 存在，**并且**不在允许集合里"——先确认有值再判断，避免空值误判。

---

## 三、异常（exception）

异常是"运行时发生的错误"。Python 用 `raise` 主动抛出异常：

```python
if limit < 1:
    raise ValueError("会话上限必须为正整数")
```

**对照 JS**：`raise ValueError("...")` 就是 JS 的 `throw new Error("...")`——都是主动抛出错误、中断当前流程。Python 的 `ValueError` 对应 JS 的 `Error` 类型（Python 按错误类型细分，如 `ValueError`/`TypeError`/`KeyError`）。

这是 `session_manager.py` 的真实代码。条件不满足时抛出异常，函数立即中止，不再往下执行。

**常见内置异常**：

| 异常 | 场景 |
| --- | --- |
| `ValueError` | 值不合法 |
| `TypeError` | 类型不对 |
| `KeyError` | 字典没有这个 key |
| `FileNotFoundError` | 文件不存在 |

项目里还有自定义异常，如 `SessionLimitReached`、`ProviderError`——它们也是异常类，只是项目自己定义的。

---

## 四、try / except：捕获并处理异常

抛出的异常如果没人处理，程序会崩溃。`try/except` 用来捕获：

```python
try:
    可能出错的代码
except 异常类型 as 变量名:
    出错后的处理
```

**对照 JS**：`try/except` 就是 JS 的 `try/catch`——`except ValueError as error` ≈ `catch (error)`。区别是 Python 可以在 `except` 后面指定**只捕获某类异常**（`except ValueError`），JS 的 `catch` 捕获所有错误。另外 Python 多了一个 `else` 子句（没出错时执行），JS 没有。

看 `app.py` 第 85–90 行的真实代码：

```python
async def start_recording(self, request):
    try:
        return web.json_response(self.get_session(request).begin())
    except ValueError as error:
        raise web.HTTPConflict(text=str(error)) from None
```

逻辑：

1. `try` 里调用 `begin()`，它可能因为状态不允许而抛 `ValueError`；
2. `except ValueError as error` 捕获它，`error` 就是异常对象；
3. 把它转换成 HTTP 409 冲突响应返回给客户端——这是"把内部异常翻译成对外的 HTTP 错误"的典型做法。

**这是服务开发的常见模式**：内部抛出领域异常，边界处捕获并转成对外的响应格式。

---

## 五、raise ... from None：隐藏异常链

上面代码最后的 `from None` 是什么？

默认情况下，在 `except` 里 `raise` 新异常时，Python 会保留原始异常信息（异常链），报错时显示"处理上述异常时又发生了异常"。加 `from None` 表示**不显示原始异常**，只抛出新的。

为什么这里要隐藏？因为 `ValueError` 是内部实现细节，对 HTTP 客户端没意义，甚至可能泄露内部信息。对外只需知道"409 冲突"和原因文本即可。

---

## 六、try / finally：无论如何都要执行的清理

`finally` 块里的代码**无论是否出错都会执行**，适合放资源清理。

**对照 JS**：`finally` 与 JS 的 `finally` 完全一样——你在前端 `try/catch/finally` 里关闭连接、清理状态的写法，可以直接搬过来（只是把 `catch` 换成 `except`）。

看 `app.py` 第 68–75 行 `lifespan()` 的真实代码：

```python
try:
    yield
finally:
    if sip:
        sip.accepting = False
    await self.sessions.close_all()
    if sip:
        await sip.stop()
```

这段是应用的生命周期管理：应用运行期间 `yield` 挂起，退出时（无论正常还是异常）`finally` 都会执行——停止 SIP、关闭所有会话、清理资源。

**为什么重要**：如果不用 `finally`，一旦运行中出错，清理代码就被跳过，连接和会话泄漏。

`try/except/finally` 三者可以组合：

```python
try:
    代码
except SomeError:
    处理错误
finally:
    清理资源（总会执行）
```

---

## 七、防御式写法小结

把 `app.py` 的三个真实片段连起来看，就是一套完整的防御式服务写法：

| 位置 | 检查/处理 | 对外结果 |
| --- | --- | --- |
| `protect()` | Origin 不在白名单 | 403 Forbidden |
| `get_session()` | 找不到会话 | 404 Not Found |
| `start_recording()` | 状态不允许（ValueError） | 409 Conflict |
| `lifespan()` | 退出时清理 | 无资源泄漏 |

共同思想：**提前检查、明确报错、出错必清理**。这是工程代码的标志性特征，也是你后面读项目代码会反复看到的模式。

---

## 八、动手任务

在 Python 交互环境里验证异常处理：

```python
>>> try:
...     x = int("abc")
... except ValueError as e:
...     print("捕获到:", e)
>>> def divide(a, b):
...     try:
...         return a / b
...     except ZeroDivisionError:
...         return "不能除以零"
...     finally:
...         print("清理完成")
>>> divide(1, 0)
```

再打开 `app.py` 第 41–90 行，对照讲解读一遍 `protect()`、`get_session()`、`start_recording()`，找出每个 `if` 和 `raise` 的作用。

---

## 九、本课验收标准

- [ ] 能读懂 `if/elif/else` 嵌套和 `and`/`or`/`in` 条件；
- [ ] 能说出 `raise` 的作用和常见异常类型；
- [ ] 能解释 `try/except` 如何捕获并转换异常；
- [ ] 能说出 `finally` 为什么适合放清理代码；
- [ ] 能解释 `raise ... from None` 的用途；
- [ ] 完成动手任务。

> **阶段二结业**：到这里，Python 基础（变量、类型、容器、函数、类、控制流与异常）全部学完。下一课进入阶段三——装饰器、异步编程、并发等进阶机制，开始接触 Studio 的核心。

---

## 十、下一课预告

**第 08 课｜装饰器与 dataclass**：理解 `@` 语法与数据类，掌握 `@dataclass(frozen=True)`、`@web.middleware`、`dataclasses.replace`，这是读 Studio 代码的关键门槛。
