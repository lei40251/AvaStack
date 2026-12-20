# 第 05 课｜函数与参数

> 本课目标：掌握函数定义、参数、返回值、作用域，动手改造 `build_tts_settings()` 增加一个引擎分支。先在独立练习中验证配置构建逻辑，再理解真实项目的修改入口。

---

## 一、回顾上一课

第 4 课学了四种容器和推导式，并用 `build_tts_settings()` 理解了字典选择。这节课聚焦函数本身——它是把一段逻辑打包复用、并给它起名字的基本单位。

我们继续用 `app.py` 里的真实函数当教材。

---

## 二、什么是函数

**函数（function）**是一段有名字、可重复调用的代码块。它接收输入（参数），做处理，返回输出（返回值）。

定义函数用 `def`。以 FunASR 的请求配置构造函数为例（[asr_client.py](../../services/studio/providers/asr_client.py#L15-L28)）

```python
def asr_start(wav_name):
    return {
        "mode": "2pass",
        "wav_name": wav_name,
        "is_speaking": True,
        "wav_format": "pcm",
        "audio_fs": 16000,
        "chunk_size": [5, 10, 5],
        "chunk_interval": 10,
        "itn": False,
    }
```

`asr_start("demo")` 返回一个字典，其中 wav_name 是 "demo"，audio_fs 是 16000，mode 是 "2pass"。传入其他会话名称，只会改变该字段。

结构：

```
def 函数名(参数):
    函数体（缩进）
    return 返回值
```

**对照 JS**：`def asr_start(wav_name)` 相当于 JS 的 `function asrStart(wavName) { return {wav_name: wavName, mode: "2pass", ...} }`。Python 用 def 定义函数，用 return 返回字典。Python 的 lambda 仅支持单个表达式。

注意：Python 用**缩进**（通常是 4 个空格）表示代码块，而不是花括号。这是 Python 语法的核心特征——JS 用 `{}`，Python 用缩进，这是读代码时最直观的视觉差异。

---

## 三、参数

参数是函数接收的输入。看 `app.py` 的真实函数：

```python
def create_app(settings):
    studio = StudioApp(settings)
    ...
    return application
```

`settings` 就是参数。调用时 `create_app(config)`，把 `config` 传进去。

### 1. 位置参数

位置参数按顺序绑定。例如保存诊断文件的函数（[trace.py](../../services/studio/diagnostics/trace.py#L93-L99)）

```python
def write_atomic(target, content):
    # 写完再替换，避免并行下载读到半份 JSON。
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(target)
```

调用 `write_atomic(target_path, json_text)` 时，target 指向目标 Path，content 是待写入的文本。交换两个实参会改变两者含义，导致文件操作失败。

### 2. 默认参数

参数可以有默认值，调用时不传就用默认值。看 `config.py` 第 166 行：

```python
def ice_servers(self, session_id, *, server=False):
```

`server=False` 是默认参数：不传时 `server` 就是 `False`。

**对照 JS**：等价于 `function f(sessionId, server = false) {}` 里的 `server = false`——语法相近（Python 用 `False`），但默认参数求值时机不同，尤其应避免使用可变默认值。那个 `*` 强制 `server` 必须按名字传（`server=True`），JS 没有对应语法，近似于 JS 里用对象传参 `f(sessionId, {server: true})` 的效果。

```python
>>> settings.ice_servers("abc")            # server 用默认 False
>>> settings.ice_servers("abc", server=True)  # 显式传 True
```

注意那个 `*`：它强制后面的参数**必须用关键字传**（`server=True`），不能只写位置 `True`。这是为了可读性——读代码时一眼看出这个开关的含义。第 8 课会再遇到这种写法。

### 3. 关键字参数

调用时写明参数名即可与位置顺序解耦。例如上面的真实函数：

```python
write_atomic(content=json_text, target=target_path)
```

调用效果与 `write_atomic(target_path, json_text)` 相同。JS 通常需要通过对象参数模拟这种能力。

---

### 4. 可变数量的位置与关键字参数

**示例：可变关键字参数如何记录诊断数据**（[services/studio/diagnostics/trace.py](../../services/studio/diagnostics/trace.py#L29-L31)）

```python
def mark(self, stage, **fields):
    self.events.append({"ms": round((time.perf_counter() - self.started) * 1000, 2),
                        "stage": stage, **fields})
```

`stage` 是必需参数，`**fields` 收集额外的关键字参数为字典。字典中的 `**fields` 将这些字段展开到事件中，因此任何模块可以附加自己的诊断指标。`mark()` 的返回值隐式为 None，实际效果是把记录追加到对象的事件列表。

读到关联代码时，可以留意一个问题：阅读第 16 课关联的 `Turn.end()`，其中 `trace.mark("input.end", reason=reason, audio_ms=self.total // 32)` 会向事件字典额外加入什么字段？

项目中的 mark 使用 **fields。若还需理解任意数量的位置参数，可用这个最小调用实验验证 *args：

```python
def describe(name, *args, enabled=True, **kwargs):
    print(name, args, enabled, kwargs)

describe("melo", 16000, 22050, enabled=False, voice="ZH")
```

输出 melo (16000, 22050) False {'voice': 'ZH'}。*args 收集剩余位置参数为元组，**kwargs 收集剩余命名参数为字典；*args 之后的 enabled 必须用关键字传。调用函数时也可以用 `f(*values, **options)` 解包参数，和 JS spread 思路相似，但命名参数是 Python 特有机制。仅位置参数以 / 标记，例如 `def f(value, /): ...`。

## 四、返回值

`return` 把结果送回调用处，并**结束函数**。

```python
def get_session(self, request):
    identifier = request.match_info["session"]
    session = self.sessions.get(identifier)
    if session is None:
        raise web.HTTPNotFound(text="会话已结束")
    return session
```

这是 `app.py` 第 77–83 行的真实函数，要点：

- 它返回找到的 `session` 对象；
- 如果没找到，用 `raise` 抛出异常（第 7 课讲），不会执行到 `return`；
- 函数可以有多个 `return` 分支，但只会执行其中一个。

没有 `return` 的函数默认返回 `None`。

---

## 五、作用域（scope）

变量有"作用范围"。函数内部定义的变量是**局部变量**，外面访问不到（这一点与 JS 函数局部变量相近，但 JS 的 let/const 还有块级作用域，Python 的普通 if/for 不创建新局部作用域）：

```python
>>> def f():
...     x = 10
...     return x
>>> f()
10
>>> x           # 报错：外面没有 x
NameError
```

看 `build_tts_settings()`：

```python
def build_tts_settings(settings):
    tts_settings = {"melo": settings}   # 局部变量
    ...
    return tts_settings
```

`tts_settings` 只在函数内部有效，通过 `return` 把值传出去。这是函数"封装"的体现：内部细节不影响外部。

函数内可以读取全局变量或修改它引用的可变对象。要在函数中重新绑定模块级名称，需要 global；要重新绑定外层函数的局部名称，需要 nonlocal（闭包）。局部名称若在赋值前读取，可能抛 UnboundLocalError。Python 的名称查找通常按局部、外层函数、全局、内置（LEGB）的顺序。

```python
def make_counter():
    count = 0
    def increment():
        nonlocal count
        count += 1
        return count
    return increment

first = make_counter()
second = make_counter()
print(first(), first(), second())
```

输出 1 2 1。每次调用 make_counter 都创建独立闭包，思路类似 JS 中函数捕获外层变量，但 Python 重新绑定需要 nonlocal。

---

## 六、动手改造：给 `build_tts_settings()` 加一个引擎分支

本课练习在独立脚本或学习副本中完成。任务：仿照现有写法，让函数支持第四种引擎（比如叫 `echo`，代表测试用的回声引擎）。

先看原函数（`app.py` 第 22–28 行）：

```python
def build_tts_settings(settings):
    tts_settings = {"melo": settings}
    if settings.tts_moss_url:
        tts_settings["moss"] = replace(settings, tts_url=settings.tts_moss_url, tts_sample_rate=22050, tts_speaker="ZH")
    if settings.tts_kokoro_url:
        tts_settings["kokoro"] = replace(settings, tts_url=settings.tts_kokoro_url, tts_sample_rate=22050, tts_speaker="ZH", tts_max_audio_seconds=60)
    return tts_settings
```

### 改造思路

要加一个引擎，需要三处配合：

1. **配置项**：在 `config.py` 的 `Settings` 里加一个字段（比如 `tts_echo_url: str = ""`），并在 `load()` 里从环境变量读取；
2. **构建分支**：在 `build_tts_settings()` 里加一个 `if` 分支；
3. **验证**：确认字典里多了这个 key。

### 分步操作

**第 1 步**：在 `config.py` 的 `Settings` 类里，`tts_kokoro_url` 那行后面加：

```python
    tts_echo_url: str = ""
```

在 `load()` 的 `return cls(...)` 里，对应加一行（注意末尾逗号）：

```python
            tts_echo_url=os.getenv("STUDIO_TTS_ECHO_URL", "").strip().rstrip("/"),
```

**第 2 步**：在 `build_tts_settings()` 里，`return` 之前加一个分支：

```python
    if settings.tts_echo_url:
        tts_settings["echo"] = replace(settings, tts_url=settings.tts_echo_url, tts_sample_rate=22050, tts_speaker="ZH")
```

**第 3 步**：验证。`dataclasses.replace` 要求传入 dataclass 实例。先在独立脚本中用最小配置类验证，不必改动或启动服务：

```python
from dataclasses import dataclass, replace

@dataclass(frozen=True)
class DemoSettings:
    tts_url: str = "http://default"
    tts_sample_rate: int = 22050
    tts_speaker: str = "ZH"
    tts_moss_url: str = ""
    tts_kokoro_url: str = ""
    tts_echo_url: str = ""

def build_tts_settings(settings):
    tts_settings = {"melo": settings}
    if settings.tts_moss_url:
        tts_settings["moss"] = replace(settings, tts_url=settings.tts_moss_url)
    if settings.tts_kokoro_url:
        tts_settings["kokoro"] = replace(settings, tts_url=settings.tts_kokoro_url)
    if settings.tts_echo_url:
        tts_settings["echo"] = replace(settings, tts_url=settings.tts_echo_url,
                                       tts_sample_rate=22050, tts_speaker="ZH")
    return tts_settings

base = DemoSettings()
with_echo = replace(base, tts_echo_url="http://localhost:9999")
assert list(build_tts_settings(base)) == ["melo"]
assert build_tts_settings(with_echo)["echo"].tts_url == with_echo.tts_echo_url
print(list(build_tts_settings(with_echo)), base.tts_url)
```

输出 ['melo', 'echo'] http://default。DemoSettings 省略了其他配置字段和各引擎的完整参数，仅用于验证分支及不可变配置派生；第 8 课详讲 dataclass。第 21 课介绍真实项目运行，第 22 课完成正式改造。

### 验证要点

- 其他可选引擎未配置且未设 `STUDIO_TTS_ECHO_URL` 时，字典只有 `melo`；
- 设了之后，字典多出 `echo` 键；
- 现有 `moss`、`kokoro` 分支不受影响。

改完把你的代码或疑问发给我，我帮你检查。

---

**读这份代码时的一个提醒**：如果把会话缓冲区设为可变默认参数，不同会话可能意外共享数据。阅读 `build_tts_settings()` 与 `get_session()` 时，也应识别哪些参数明确要求按名称传递。

## 七、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能说出函数的结构（def、参数、缩进函数体、return）；
- [ ] 能区分位置参数、默认参数、关键字参数；
- [ ] 理解 `ice_servers(self, session_id, *, server=False)` 里 `*` 和默认值的作用；
- [ ] 理解局部变量与作用域；
- [ ] 动手改造 `build_tts_settings()` 增加引擎分支（至少完成代码修改）。

---

## 八、下一课预告

**第 06 课｜类与对象**：掌握 `class`、`self`、`__init__`、实例方法，用 `StudioApp` 和 `Session` 理解面向对象，并仿照 `StudioApp` 写一个管理会话列表的小类。
