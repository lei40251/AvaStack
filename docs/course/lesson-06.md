# 第 06 课｜类与对象

> 本课目标：掌握 `class`、`self`、`__init__`、实例方法，用 `StudioApp` 和 `Session` 理解面向对象，并仿照 `StudioApp` 写一个管理会话列表的小类。

---

## 一、回顾与前五课定位

前五课：变量、类型、容器、函数。这些都是"数据 + 操作数据的函数"。

第 6 课进入**面向对象（OOP）**：把"数据"和"操作数据的函数"打包到一个**对象**里。这是理解 Studio 架构的关键——`Session`、`SessionManager`、`StudioApp` 全都是类。

先看一个直观对比：

```python
# 面向过程：数据和函数分开
session_id = "abc"
session_state = "connecting"
def close_session(id, state):
    ...

# 面向对象：数据和函数打包进对象
session = Session(...)
session.close()
```

对象让"属于这个东西的操作"跟着东西本身走，代码更接近现实世界的思维方式。

---

## 二、类与对象的基本概念

- **类（class）**：蓝图/模板，描述"一类东西有哪些属性和行为"；
- **对象（object）**：按蓝图造出来的具体实例；
- **属性**：对象保存的数据（变量）；
- **方法**：对象能做的事（函数）。

类比：类是"数字人设计图"，对象是"按图纸造出来的某个数字人"，属性是它的名字/状态，方法是它能说话/能关闭。

---

## 三、`class` 与 `__init__`

定义类用 `class`，`__init__` 是初始化方法，通常在 __new__ 创建实例之后自动调用，用来初始化属性（本课先了解 __init__）。

看 `session.py` 第 26–36 行的真实代码（简化）：

```python
class Session:
    """每条媒体连接独立持有输入、对话轮次和播放缓冲。"""

    def __init__(self, connection, providers, settings, *, auto=False, direct=False, video=True):
        self.id = uuid.uuid4().hex
        self.connection = connection
        self.providers = providers
        self.settings = settings
        self.direct_stream = None
        ...
```

要点：

1. `class Session:` 定义一个类；
2. `def __init__(self, ...)` 是构造方法，名字固定，前后各两个下划线；
3. 普通实例方法的首个参数惯例写作 `self`（Python 没有把 self 保留为关键字），代表"被创建的这个对象本身"；
4. `self.xxx = ...` 是在给对象设置属性；
5. `__init__` 只能返回 None，通常省略 return。

**对照 JS**：`class Session:` 就是 JS 的 `class Session {}`；`__init__` 就是 `constructor`；`self` 就是 `this`。创建对象 Python 写 `Session(...)`，JS 写 `new Session(...)`——Python 没有 `new` 关键字。

```javascript
// JS
class Session {
  constructor(id) { this.id = id }
}
const s = new Session("a")
```

```python
# Python
class Session:
    def __init__(self, sid):
        self.id = sid
s = Session("a")
```

两页代码逐行对应：`constructor` → `__init__`，`this` → `self`，去掉 `new`。

创建对象：

```python
session = Session(connection, providers, settings, auto=True)
```

在真实类中，这会创建实例后调用 `__init__` 初始化；`self` 就是新建的 `session` 对象。前面的简化 Session(sid) 仅用于说明 JS 对照。

---

## 四、`self` 是什么

`self` 是理解面向对象最关键的概念。它是**对象自身的引用**。

当你调用 `session.close()` 时，Python 内部其实等价于 `Session.close(session)`——把对象自己作为第一个参数传进去。`self` 就是这个参数。

**对照 JS**：`self` 对应的就是 JS 的 `this`。一个语法区别是 JS 的 `this` 是**隐式**的（方法里直接写 `this.id`），Python 要求把 `self` **显式**写成方法的第一个参数（`def close(self): self.id`）。可以借 this 理解 self 的角色，同时注意 Python 的实例方法会自动绑定接收者，而 JS 普通方法的 this 由调用方式决定。

看 `Session` 里的属性赋值：

```python
self.id = uuid.uuid4().hex      # 给"这个对象"设 id
self.connection = connection    # 把传进来的 connection 存成属性
```

没有 `self.`，变量就只是普通的局部变量，不会成为对象的一部分。加上 `self.`，才是"这个对象持有的数据"。

**记忆口诀**：`self` = "我这个对象"，凡是"我的属性"都写 `self.xxx`。

---

## 五、实例方法

普通实例方法通常在类中定义，第一个参数惯例写作 `self`；类方法和静态方法在第 14 课补充。看 `Session` 的真实方法：

```python
    # 根据当前轮次及处理任务判断会话是否仍在工作
    @property
    def busy(self):
        return self.turn_task is not None and not self.turn_task.done()

    def attach(self, track):
        if self.closed or self.asr_task is not None:
            return
        ...
```

- `busy` 是一个**属性方法**（`@property`），用 `session.busy` 访问，不用加括号；
- `attach` 是普通方法，用 `session.attach(track)` 调用；
- 方法内部通过 `self.xxx` 读写对象的属性。

**对照 JS**：`@property` 就是 JS class 里的 getter——`get busy() { ... }`。两者都是"用起来像属性、内部其实是方法"：`session.busy`（Python）对应 `session.busy`（JS），都不加括号。

`@property` 是装饰器（第 8 课详讲），这里先理解为"把方法伪装成属性"。

---

## 六、用 `SessionManager` 理解"对象管理对象"

先看 StudioApp.__init__（简化），它在自身创建时构造会话管理器，并保存配置对象：

```python
self.settings = settings
self.sessions = SessionManager(settings.max_sessions)
```

`session_manager.py` 第 12–43 行：

```python
class SessionManager:
    def __init__(self, limit):
        if limit < 1:
            raise ValueError("会话上限必须为正整数")
        self.limit = limit
        self._sessions = {}
        self._leases = {}
        self._closing = {}

    def create(self, connect, providers, settings, *, auto=False, direct=False, video=True, lease_seconds=None):
        if len(self._sessions) >= self.limit:
            raise SessionLimitReached
        ...
        session = Session(connect(), providers, settings, auto=auto, direct=direct, video=video)
        self._sessions[session.id] = session
        ...
        return session
```

要点：

- `SessionManager` 用一个字典 `self._sessions` 保存所有会话对象；
- `create()` 方法负责创建 `Session` 对象并存进字典；
- 创建前检查数量上限 `self.limit`。

这体现了对象之间的**协作**：`StudioApp` 持有 `SessionManager`，`SessionManager` 管理多个 `Session`，`Session` 持有连接、流、对话等对象。一层套一层，这就是项目的对象结构：

```
StudioApp
  └── SessionManager (_sessions 字典)
        ├── Session A
        └── Session B
              └── connection / audio_input / playback ...
```

---

## 七、动手任务：仿写一个会话管理小类

在 Python 交互环境或编辑器里，仿照 `StudioApp` / `SessionManager` 写一个简化版：

```python
class Session:
    def __init__(self, sid):
        self.id = sid
        self.closed = False

    def close(self):
        self.closed = True


class SessionManager:
    def __init__(self, limit):
        self.limit = limit
        self._sessions = {}

    def create(self, sid):
        if len(self._sessions) >= self.limit:
            raise ValueError("会话已满")
        session = Session(sid)
        self._sessions[sid] = session
        return session

    def get(self, sid):
        return self._sessions.get(sid)
```

运行验证：

```python
>>> mgr = SessionManager(2)
>>> s1 = mgr.create("a")
>>> s2 = mgr.create("b")
>>> mgr.create("c")        # 报错：会话已满
>>> mgr.get("a").id
'a'
>>> s1.close()
>>> s1.closed
True
```

这是同步简化练习，真实 Session.close 是异步方法；manager 中仍保留已关闭对象，完整回收、重复关闭和租期将在第 16 课学习。对照真实代码，体会 `self`、`__init__`、实例方法和字典管理的用法。

---


## 与 JS/TS 的关键差异

| 主题 | JS/TS | Python |
| --- | --- | --- |
| 实例创建 | new 加 constructor | 类调用创建实例，__init__ 负责初始化 |
| 接收者 | 普通方法的 this 由调用方式决定，取出方法后可能丢失 this | self 显式写在形参中；通过实例取得普通方法时自动绑定该实例 |
| 类属性 | static 属性属于类；普通字段通常属于实例 | 类体中的属性被实例共享查找；给实例赋值可能覆盖同名类属性 |
| 属性控制 | JS 可用 getter/setter、#private；TS 有可见性限制 | @property 可封装取值和赋值；_name 是约定，__name 触发名称改写 |

**行为对照**：

```javascript
class Session {
  constructor(id) {
    this.id = id
  }
  getId() {
    return this.id
  }
}
const session = new Session('A')
const read = session.getId
try {
  console.log(read())
} catch (e) {
  console.log(e.name)
}
```

```python
class Session:
    def __init__(self, session_id):
        self.id = session_id

    def get_id(self):
        return self.id

session = Session("A")
read = session.get_id
print(read())
```

JS 输出 TypeError；Python 输出 A。JS 可显式 bind 接收者，Python 的实例方法对象已经包含接收者。

**Studio 易错点**：将 `sessions = []` 写在类体中会共享这个列表，而在 `__init__` 中初始化 `self.sessions = []` 通常使各实例拥有独立列表。传递 `session.close` 等绑定方法作为回调时，也需要区分传递方法与立即调用方法。

**回顾练习**：创建两个会话实例，将列表分别定义为类属性和实例属性，预测修改其中一个列表后另一个实例观察到的结果。

---

## 八、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能说出类与对象的区别；
- [ ] 能解释 `__init__` 的作用和 `self` 的含义；
- [ ] 理解实例方法如何读写 `self.xxx`；
- [ ] 能说出 `StudioApp → SessionManager → Session` 的对象层次；
- [ ] 完成仿写小类的动手任务。

---

## 九、下一课预告

**第 07 课｜控制流与异常**：掌握 `if/else`、`raise`、`try/except/finally`，用 `app.py` 的 `protect()` 中间件和 `get_session()` 理解服务的防御式写法。
