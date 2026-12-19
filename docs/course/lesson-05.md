# 第 05 课｜函数与参数

> 本课目标：掌握函数定义、参数、返回值、作用域，动手改造 `build_tts_settings()` 增加一个引擎分支。这是第一次真正修改项目代码。

---

## 一、回顾上一课

第 4 课学了四种容器和推导式，并用 `build_tts_settings()` 理解了字典选择。这节课聚焦函数本身——它是把一段逻辑打包复用、并给它起名字的基本单位。

我们继续用 `app.py` 里的真实函数当教材。

---

## 二、什么是函数

**函数（function）**是一段有名字、可重复调用的代码块。它接收输入（参数），做处理，返回输出（返回值）。

定义函数用 `def`：

```python
def greet(name):
    return "你好，" + name
```

调用：

```python
>>> greet("小明")
'你好，小明'
```

结构：

```
def 函数名(参数):
    函数体（缩进）
    return 返回值
```

**对照 JS**：`def greet(name): return "你好，" + name` 相当于 JS 的 `function greet(name) { return "你好，" + name }` 或箭头函数 `const greet = (name) => "你好，" + name`。区别是 Python 用 `def` 而非 `function`/`=>`，且没有箭头函数这种简写。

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

最常见的参数，按位置一一对应：

```python
def add(a, b):
    return a + b

>>> add(1, 2)     # a=1, b=2
3
```

### 2. 默认参数

参数可以有默认值，调用时不传就用默认值。看 `config.py` 第 166 行：

```python
def ice_servers(self, session_id, *, server=False):
```

`server=False` 是默认参数：不传时 `server` 就是 `False`。

**对照 JS**：等价于 `function f(sessionId, server = false) {}` 里的 `server = false`——默认参数两边写法几乎一样（只是 Python 用 `False` 大写）。那个 `*` 强制 `server` 必须按名字传（`server=True`），JS 没有对应语法，近似于 JS 里用对象传参 `f(sessionId, {server: true})` 的效果。

```python
>>> settings.ice_servers("abc")            # server 用默认 False
>>> settings.ice_servers("abc", server=True)  # 显式传 True
```

注意那个 `*`：它强制后面的参数**必须用关键字传**（`server=True`），不能只写位置 `True`。这是为了可读性——读代码时一眼看出这个开关的含义。第 8 课会再遇到这种写法。

### 3. 关键字参数

调用时写明 `参数名=值`，就不依赖位置顺序：

```python
>>> add(b=2, a=1)     # 同样得 3
```

**对照 JS**：JS 没有原生关键字参数，通常靠传对象模拟——`add({b: 2, a: 1})`。Python 的 `add(b=2, a=1)` 是语言原生支持的，更简洁。这是 Python 相对 JS 的一个便利之处。

---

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

变量有"作用范围"。函数内部定义的变量是**局部变量**，外面访问不到（这一点和 JS 的函数作用域完全一致，JS 里函数内 `let` 的变量外面也访问不到）：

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

函数内部可以读取外部的全局变量，但默认不能修改它（要改需用 `global` 声明，本项目基本不用）。

---

## 六、动手改造：给 `build_tts_settings()` 加一个引擎分支

这是本课最重要的一步——**第一次修改项目代码**。任务：仿照现有写法，让函数支持第四种引擎（比如叫 `echo`，代表测试用的回声引擎）。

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

**第 3 步**：验证。写一个小脚本（或用交互环境）确认逻辑：

```python
>>> from types import SimpleNamespace
>>> s = SimpleNamespace(tts_moss_url="", tts_kokoro_url="", tts_echo_url="http://localhost:9999")
>>> # 用 build_tts_settings 的逻辑手动跑一遍，确认返回字典含 "echo"
```

> 说明：这里用 `SimpleNamespace` 造一个假 settings 对象做验证，不必真的启动服务（启动需要 Docker 和模型）。第 19 课会讲怎么真正跑起来。

### 验证要点

- 不设 `STUDIO_TTS_ECHO_URL` 时，字典只有 `melo`（行为不变）；
- 设了之后，字典多出 `echo` 键；
- 现有 `moss`、`kokoro` 分支不受影响。

改完把你的代码或疑问发给我，我帮你检查。

---

## 七、本课验收标准

- [ ] 能说出函数的结构（def、参数、缩进函数体、return）；
- [ ] 能区分位置参数、默认参数、关键字参数；
- [ ] 理解 `ice_servers(self, session_id, *, server=False)` 里 `*` 和默认值的作用；
- [ ] 理解局部变量与作用域；
- [ ] 动手改造 `build_tts_settings()` 增加引擎分支（至少完成代码修改）。

---

## 八、下一课预告

**第 06 课｜类与对象**：掌握 `class`、`self`、`__init__`、实例方法，用 `StudioApp` 和 `Session` 理解面向对象，并仿照 `StudioApp` 写一个管理会话列表的小类。
