# 第 07 课｜控制流与异常

> 本课目标：掌握 `if/else`、`raise`、`try/except/finally`，用 `app.py` 的 `protect()`、`get_session()`、`start_recording()` 理解服务的防御式写法。这是阶段二（Python 基础）的收官课。

---

## 一、回顾：阶段二走到这里

前六课：变量、类型、容器、函数、类与对象。这节课补上最后一块基础——**控制流**（决定代码执行顺序）和**异常**（处理出错情况）。

学完本课的条件、循环与异常，Python 基础部分的课程目标即告完成，下一课进入阶段三的进阶机制（装饰器、异步、并发）。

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

### 循环与流程控制

for 遍历可迭代对象，while 在条件满足时重复。Python 的 range(stop) 不包含 stop，enumerate 可同时取得索引和值，zip 将若干可迭代对象配对（默认到最短结束）。break 跳出当前循环，continue 跳过当前迭代；循环的 else 只在没有通过 break 提前结束时执行。JS 常使用 for...of、传统计数循环及 while；JS 没有 Python 的循环 else 语法。

LLM 网络事件的循环与流程控制（[llm_client.py](../../services/studio/providers/llm_client.py#L47-L59)）

```python
async for line in response.content:
    line = line.decode().strip()
    if line == "data: [DONE]":
        break
    if not line.startswith("data:"):
        continue
    event = json.loads(line[5:])
    if event.get("error"):
        raise ProviderError("llm_returned_error")
    choices = event.get("choices") or []
    text = choices[0].get("delta", {}).get("content") if choices else None
```

这段 async for 是项目中读取 SSE 的循环。遇到 [DONE] 时 break 终止；非 data: 行使用 continue 跳过；正常数据使用 json.loads 解析。先忽略 async 细节，下一阶段会学。

enumerate、range 和循环 else 可以用下面的小实验验证行为。

```python
for index, engine in enumerate(["melo", "", "kokoro"]):
    if not engine:
        continue
    print(index, engine)

for number in range(3):
    if number == 1:
        break
else:
    print("not found")

count = 0
while count < 2:
    print(count)
    count += 1
```

输出依次为 0 melo、2 kokoro、0、1。实际连续音频处理中的 while True 和 break/异常退出将在第 11、16 课进一步看到。

## 三、异常（exception）

异常是"运行时发生的错误"。Python 用 `raise` 主动抛出异常：

```python
if limit < 1:
    raise ValueError("会话上限必须为正整数")
```

**对照 JS**：`raise ValueError("...")` 就是 JS 的 `throw new Error("...")`——都是主动抛出错误、中断当前流程。Python 的 `ValueError` 可用 JS 的 `Error` 类比（Python 按错误类型细分，如 `ValueError`/`TypeError`/`KeyError`）。

这是 `session_manager.py` 的真实代码。当 limit < 1 时抛出异常，函数开始异常退出；若有 finally 或上层处理逻辑，会按相应语义执行。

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

未捕获异常会退出当前执行路径；它可能终止脚本、使任务失败，或由 Web 框架转成错误响应。`try/except` 用来捕获：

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

默认情况下，在 `except` 里 `raise` 新异常时，Python 会保留原始异常信息（异常链），报错时显示"处理上述异常时又发生了异常"。加 `from None` 表示隐藏 traceback 默认显示的异常上下文，原始异常可能仍保存在 __context__ 中；显式 `raise NewError(...) from error` 则建立原因链。

这里将内部 ValueError 翻译为 HTTP 409。from None 控制 traceback 的显示，并不是对外响应的安全过滤；响应文本仍由 HTTP 异常的内容和框架决定。

---

### 自定义异常及重新抛出

```python
class ProviderError(Exception):
    pass

try:
    try:
        int("bad")
    except ValueError as error:
        raise ProviderError("invalid provider response") from error
except ProviderError as error:
    print(type(error.__cause__).__name__, str(error))
```

输出 ValueError invalid provider response。使用裸 raise 可以在 except 中重新抛出原异常，保留其 traceback。JS 的 Error cause 概念可类比显式异常链。

## 六、try / finally：退出时的清理

进入 try 后，正常退出、return 或异常展开一般都会执行 finally。进程被强制终止、清理自身失败等情形不能保证完成全部资源释放。

**对照 JS**：`finally` 与 JS 的 `finally` 具有类似的清理作用——你在前端 `try/catch/finally` 里关闭连接、清理状态的写法，可以直接搬过来（只是把 `catch` 换成 `except`）。

看 `app.py` 第 68–75 行 `lifespan()` 的真实代码：

**示例：真实会话清理为何使用 finally**（[services/studio/session/session_manager.py](../../services/studio/session/session_manager.py#L62-L67)）

```python
async def _release(self, session):
    try:
        await session.close()
    finally:
        self._sessions.pop(session.id, None)
        self._closing.pop(session.id, None)
```

`_release()` 先等待会话关闭，再从两个字典中删除会话和关闭任务。即使 `session.close()` 抛出异常，finally 仍会执行。`pop(key, None)` 允许键已经不存在，避免清理过程再次触发 KeyError。异步相关语法将在第 9–10 课学习。

这里有个值得推演的情形：如果 `session.close()` 抛出 RuntimeError，两个字典中的记录会怎样，异常是否会继续传播？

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

这段是应用的生命周期管理：应用运行期间 `yield` 挂起，退出时框架驱动生成器恢复/关闭，finally 先阻止新 SIP 来电、再关闭会话、最后停止 SIP。每个清理步骤仍可能失败，需结合异常边界理解。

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
| `lifespan()` | 退出时安排清理 | 降低资源泄漏风险 |

共同思想：提前检查、明确报错、在退出路径安排清理。这是工程代码的标志性特征，也是你后面读项目代码会反复看到的模式。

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

**读这份代码时的一个提醒**：解析配置或 API 输入时，必须按照 Python 实际抛出的异常分类处理。应避免过宽地捕获异常并继续执行；也不要在 finally 中 return 覆盖原异常或返回值。

## 九、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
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
