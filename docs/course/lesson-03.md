# 第 03 课｜数据类型与变量

> 本课目标：掌握 Python 基本类型与类型注解，理解 `str | None` 和"可变/不可变"，能用 Python 交互环境复现 `Settings` 的字段。

---

## 一、回顾上一课

第 2 课我们学了变量、常量、import、模块与包，并打开了 `config.py`。这节课深入它的核心——`Settings` 类里的字段类型。

你会看到这样的写法：

```python
port: int
origin: str
data_dir: Path
server_turn_url: str | None = None
```

这些 `: int`、`: str | None` 就是**类型注解**，是这节课的主角。

---

## 二、什么是类型

**类型（type）**是对数据种类的分类。Python 里每个值都有类型：

```python
29400          # 整数
"中文女"        # 字符串
True           # 布尔值
```

用 `type()` 函数可以查看：

```python
>>> type(29400)
<class 'int'>
>>> type("中文女")
<class 'str'>
>>> type(True)
<class 'bool'>
```

（>>> 表示在 Python 交互环境里输入，`<class ...>` 是输出结果。）

---

## 三、类型注解

Python 允许在变量名后面写 `: 类型`，说明"这个变量应该放什么类型的值"：

```python
port: int = 29400        # port 应该是整数
origin: str = ""         # origin 应该是字符串
rtc_diagnostics: bool = False   # 应该是布尔值
```

**对照 JS**：如果你用过 TypeScript，`port: int = 29400` 对应 `let port: number = 29400`——非常相似。但有个关键区别：TS 在编译期会检查类型（写错会报错），而 Python 的类型注解**运行时完全不检查**。它更像 comment 级别的提示，给人和工具（如 IDE、类型检查器）看。

重点：**类型注解是给人和工具看的提示，Python 运行时不会强制检查**。写 `port: int = "abc"` 也不会报错——它不像 Java 那样是硬约束。

它的价值在于：

1. **可读性**：看一眼就知道字段该放什么；
2. **工具支持**：编辑器能据此提示、检查；
3. **文档作用**：类型本身成了说明。

`config.py` 的 `Settings` 就大量使用类型注解，让每个配置字段的含义一目了然。

---

## 四、四个基本类型

### 1. int（整数）

```python
port: int              # 端口，如 29400
max_sessions: int = 4  # 会话上限
```

### 2. str（字符串）

用引号包起来的文本，单引号双引号都可以：

```python
origin: str            # 允许来源
tts_speaker: str = "中文女"
```

字符串可以拼接、去空格：

```python
>>> "a" + "b"
'ab'
>>> "  hi  ".strip()
'hi'
```

`config.py` 里 `os.getenv(...).rstrip("/")` 就是去掉字符串末尾的 `/`。

### 3. bool（布尔值）

只有两个值：`True` 和 `False`（注意首字母大写）。

**对照 JS**：JS 是 `true`/`false`（小写），Python 是 `True`/`False`（大写）。这是最容易写错的地方——前端手写 Python 时几乎必然会把 `True` 写成 `true` 导致报错。

```python
rtc_diagnostics: bool = False
browser_ice_relay_only: bool = False
```

`config.py` 里常见这样的写法：

```python
browser_ice_relay_only = os.getenv("STUDIO_ICE_RELAY_ONLY") == "1"
```

`==` 是"比较"，结果是布尔值：环境变量等于 "1" 时得到 `True`，否则 `False`。这是把字符串开关转成布尔值的惯用写法。

### 4. Path（路径）

`Path` 来自 `pathlib` 模块，表示文件系统路径：

```python
from pathlib import Path
data_dir: Path = Path("/data")
```

它比普通字符串更好用，比如 `/` 运算符可以拼接路径：

```python
>>> p = Path("/data")
>>> p / "trace"
PosixPath('/data/trace')
```

`config.py` 里 `secrets / name` 就是这种路径拼接。

---

## 五、`str | None`：可以为空的类型

`server_turn_url: str | None = None` 这行包含两个新东西：

1. **`str | None`**：表示"要么是字符串，要么是 `None`"；`|` 读作"或"，这种类型叫**联合类型**。
2. **`None`**：Python 里表示"空值/没有值"，是一个特殊的值。

**对照 JS**：`None` ≈ JS 的 `null`（表示"没有值"）；`str | None` ≈ TypeScript 的 `string | null`。`|` 这个"或"的写法在 TS 里你已经很熟了，Python 3.10+ 借用了同样的语法。注意 Python 没有 `undefined` 这种东西，只有 `None`。

为什么要允许 `None`？看 `config.py` 第 43 行的注释：

> 服务端 TURN 覆盖值：`None` 复用浏览器地址，空字符串禁用

也就是说这个字段有三种状态：

| 值 | 含义 |
| --- | --- |
| `None` | 没设置，复用浏览器的 TURN 地址 |
| `""`（空字符串） | 显式禁用服务端 TURN |
| 一个 URL 字符串 | 用这个地址 |

一个类型表达不了这三种状态，所以用 `str | None`。这是 Python 3.10+ 的写法（本项目用 3.12，本机 3.13，都支持）。

> 注意：`None` 和 `""` 不一样。`None` 是"没值"，`""` 是"有值，但内容是空的"。

**验收点**：能说出 `str | None` 是什么意思。

---

## 六、可变与不可变

数据类型分两大类：

| 类别 | 含义 | 例子 |
| --- | --- | --- |
| **不可变（immutable）** | 创建后内容不能改 | `int`、`str`、`bool`、`None`、`Path` |
| **可变（mutable）** | 创建后内容可以改 | `list`（列表）、`dict`（字典）、`set`（集合） |

**对照 JS**：JS 里 `const` 只保证"变量指向不变"，对象内容照样能改（`const obj = {}; obj.x = 1` 是允许的）。Python 的不可变是**值本身不可变**——`s = "abc"` 后 `s[0] = "x"` 直接报错，和 JS 的 `const` 语义不同。不过 Python 的可变/不可变分类（list/dict 可变，str/int 不可变）和 JS 的对象/基本类型划分思路很像。

体验一下区别：

```python
>>> s = "abc"
>>> s[0] = "x"        # 字符串不可变，报错 TypeError
```

```python
>>> nums = [1, 2, 3]   # 列表可变
>>> nums[0] = 9
>>> nums
[9, 2, 3]
```

这解释了第 2 课的一个细节：`config.py` 用全大写的 `AVATAR_UPLOAD_MAX = 32 * 1024 * 1024` 当常量——因为整数是不可变的，值本身改不了。

---

## 七、`frozen=True` 的作用

回到 `Settings` 类第 15 行：

```python
@dataclass(frozen=True)
class Settings:
    ...
```

`frozen=True` 让这个类的**实例创建后不能被修改**。看个对比：

```python
# 普通 dataclass：可以改
s.port = 30000        # 允许

# frozen=True：改不了
s.port = 30000        # 抛出 FrozenInstanceError
```

**对照 JS**：`frozen=True` 相当于 `Object.freeze(settings)`——创建后不能改属性。项目里用它是为了防止共享配置被误改。

为什么配置要"冻结"？因为 `Settings` 对象被所有会话和服务共享（第 2 课注释里写了"配置对象供会话与服务适配器共用"）。如果任何一个会话能改配置，就会影响所有会话，引发难以排查的问题。

**统一在启动时解析一次，之后只读不改**——这是配置设计的常见原则。第 8 课讲 `@dataclass` 时会完整展开。

**验收点**：能说出为什么配置对象要冻结。

---

## 八、本课动手任务：用 Python 交互环境复现字段

在本机终端输入 `python` 进入交互环境（出现 `>>>` 提示符），然后逐行输入：

```python
>>> from pathlib import Path
>>> port: int = 29400
>>> origin: str = "https://example.com"
>>> data_dir: Path = Path("/data")
>>> server_turn_url: str | None = None
>>> browser_ice_relay_only = ("1" == "1")
>>> print(type(port), type(origin), type(data_dir), type(server_turn_url))
>>> print(browser_ice_relay_only)
>>> print(data_dir / "trace")
```

观察输出，确认每个值的类型。再试一下不可变性：

```python
>>> s = "abc"
>>> s[0] = "x"
```

看到 `TypeError` 报错就对了——这正好证明字符串不可变。

输入 `exit()` 退出交互环境。

---

## 九、本课验收标准

- [ ] 能说出 `int`、`str`、`bool`、`Path` 分别表示什么；
- [ ] 能解释类型注解 `: int` 的作用，以及"Python 运行时不强制检查"；
- [ ] 能说出 `str | None` 的含义；
- [ ] 能说出为什么 `Settings` 要 `frozen=True`；
- [ ] 完成动手任务，在交互环境里复现字段并观察输出。

---

## 十、下一课预告

**第 04 课｜列表、字典、元组、集合**：掌握四种容器，学习索引、键值对、遍历与推导式，并用 `build_tts_settings()` 理解为什么那里用字典。
