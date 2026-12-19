# 第 02 课｜读懂第一个文件：变量、常量、import 与模块

> 本课目标：理解变量、常量、`import`、模块与包的概念，能读懂 `config.py` 开篇，并完成一份配置字段的中文注释对照表。

---

## 一、回顾上一课

第 1 课我们建立了全局地图：Studio 是总调度，一轮对话经过"采集 → 识别 → 生成 → 合成渲染 → 回传"5 个环节，入口文件 `__main__.py` 只有 6 行。

这节课我们打开真正的配置文件 `config.py`，学会 Python 最基础的四个概念：**变量、常量、import、模块**。

---

## 二、变量（variable）

变量就是"给一个值起名字"，用 `=` 赋值。

```python
port = 29400          # 把整数 29400 存进名叫 port 的变量
name = "中文女"        # 把文字存进 name
enabled = True        # 把布尔值存进 enabled
```

**对照 JS**：等价于 `let port = 29400; let name = "中文女"; let enabled = true`。区别是 Python **不需要 `let`/`const` 关键字**，直接 `名字 = 值` 就是赋值；另外布尔值 Python 是首字母大写的 `True`（JS 是小写 `true`）。

关键点：

- `=` 是**赋值**（把右边的值放到左边的名字里），不是数学里的"相等"；
- 变量的值可以改变：`port = 29400` 之后再写 `port = 30000`，名字还是 `port`，值变了；
- 变量名由字母、数字、下划线组成，不能以数字开头。

在 `config.py` 的 `load()` 方法里，到处都是变量：

```python
origin = os.getenv("STUDIO_ORIGIN", "").rstrip("/")
turn_url = os.getenv("TURN_URL", "")
max_sessions = int(os.getenv("STUDIO_MAX_SESSIONS", "4"))
```

这些都是在"从环境变量读数，存进变量"。

---

## 三、常量（constant）

常量是"约定不改的变量"。Python 没有强制的常量语法，靠**全大写命名**来约定：

```python
AVATAR_UPLOAD_MAX = 32 * 1024 * 1024   # 头像上传上限：32MB
```

这行在 `config.py` 第 11 行。为什么全大写？这是给读代码的人一个信号：**这个值不应该被修改**。

**对照 JS**：JS 里会写 `const AVATAR_UPLOAD_MAX = 32 * 1024 * 1024`，靠 `const` 关键字禁止重新绑定变量。Python 没有 `const`，而是靠**全大写命名**这个约定来提示"这是常量"——是约定，不是强制（技术上你仍能改它，但没人会这么做）。

注意 `32 * 1024 * 1024` 是一个表达式，Python 会先算出结果 `33554432`，再存进变量。所以它等价于直接写 `33554432`，但前者更清楚地表达"32 MiB（32 × 1024 × 1024 字节）"。

---

## 四、import 与模块（module）

**模块**是 Python 中可导入的代码和命名空间，常见形式为一个 `.py` 文件，也可以是内置或扩展模块。**import** 是把别的模块里的东西拿来用。

`config.py` 开头有 7 行 import：

```python
import base64       # 标准库：Base64 编解码
import hashlib      # 标准库：哈希算法
import hmac         # 标准库：HMAC 签名
import os           # 标准库：操作系统接口（读环境变量）
import time         # 标准库：时间
from dataclasses import dataclass   # 从 dataclasses 模块里只取 dataclass
from pathlib import Path            # 从 pathlib 模块里只取 Path
```

两种写法要分清：

| 写法 | 含义 | 使用方式 | JS 对照 |
| --- | --- | --- | --- |
| `import os` | 导入整个模块 | `os.getenv(...)` | `import * as os from 'os'` |
| `from pathlib import Path` | 只导入一个东西 | 直接写 `Path(...)` | `import { Path } from 'pathlib'` |

**对照 JS**：`import os` 相当于 `import * as os from 'os'`（整个命名空间），`from pathlib import Path` 相当于 `import { Path } from 'pathlib'`（具名导入）。用的时候，前者要带模块名 `os.getenv(...)`，后者直接写 `Path(...)`——使用形式接近，但 Python 的具名导入是当前对象绑定，详见本课差异小节。

`import` 的来源有三类：

1. **Python 标准库**：`os`、`time`、`pathlib`、`dataclasses` 等，安装 Python 自带；
2. **第三方库**：需要额外安装，如 `aiohttp`；
3. **项目自己的模块**：如 `from ..config import Settings`。

`os.getenv()` 是这节课会反复见到的函数：读取环境变量。第一个参数是变量名，第二个是"读不到时的默认值"。

```python
os.getenv("STUDIO_PORT", "29400")   # 读 STUDIO_PORT，没有就用 "29400"
```

**对照 JS**：`os.getenv("STUDIO_PORT", "29400")` ≈ `process.env.STUDIO_PORT ?? '29400'`——Python 的第二个参数是缺失时的默认值。你在前端读环境变量的思路可以直接迁移过来。

---

## 五、包与相对导入

**包（package）**组织子模块；普通包有 `__init__.py`，命名空间包可以没有。Studio 使用普通包。

项目结构：

```
services/studio/
├── __init__.py        # 说明这是一个包
├── __main__.py        # 启动入口
├── config.py          # 配置文件（本课主角）
└── api/
    ├── __init__.py
    └── app.py         # 从 config 导入 Settings
```

在 `api/app.py` 里有这样一行（第 11 行）：

```python
from ..config import Settings
```

这是**相对导入**：

- `..` 表示"上一级目录"（从 `api/` 回到 `studio/`）；
- `.` 表示"当前目录"；
- 所以这句的意思是：**从父包的 config 模块导入 Settings 这个类**。相对导入按包层级解析；它不是任意文件系统相对路径。

**对照 JS**：`from ..config import Settings` 就是 `import { Settings } from '../config'`——`..` 对应 `../`（上一级），`.` 对应 `./`（当前级）。两者使用相对定位的思路相近，Python 还要求正确的包上下文。

对比第 1 课 `__main__.py` 里的 `from .api.app import main`：

- `.api.app` = 当前目录下的 `api/app.py`；
- `..config` = 上一级目录的 `config.py`。

**验收点**：能解释 `from ..config import Settings` 中 `..` 的含义，以及它导入了什么。

---

## 六、`Settings` 类是什么（先建立印象）

`config.py` 的核心是第 15 行开始的 `Settings` 类：

```python
@dataclass(frozen=True)
class Settings:
    port: int
    origin: str
    asr_url: str
    ...
```

现在你只需要知道：

- `class Settings:` 定义了一个叫"设置"的类，它是**一组配置字段的集合**；
- `port: int` 这样的行声明了一个字段，`: int` 表示"这个字段应该是整数"；
- `@dataclass(frozen=True)` 是一个装饰器（第 08 课详细讲），这里先理解为"自动生成样板代码，并限制实例字段的重新赋值"；
- 很多字段后面有 `= 默认值`，如 `max_sessions: int = 4`，表示不提供时用 4。

第 3 课会专门讲这些数据类型，第 6 课讲类，这里先混个脸熟。

---

## 七、本课动手任务：配置字段中文注释对照表

打开 `services/studio/config.py`，看第 16-77 行的 `Settings` 字段，做一张对照表。格式如下（前 5 行已填好作示例）：

| 字段名 | 类型 | 默认值 | 中文含义（你来填） |
| --- | --- | --- | --- |
| `port` | int | 无 | HTTP 服务监听端口 |
| `origin` | str | 无 | 部署入口的允许来源 |
| `asr_url` | str | 无 | FunASR WebSocket 接口地址 |
| `tts_url` | str | 无 | TTS HTTP 服务地址 |
| `tts_speaker` | str | 无 | 提交给 TTS 的说话人 ID |
| `tts_sample_rate` | int | 无 | （你来填） |
| `render_url` | str | 无 | （你来填） |
| `llm_url` | str | 无 | （你来填） |
| `llm_model` | str | 无 | （你来填） |
| `max_sessions` | int | 4 | （你来填） |
| `rtc_diagnostics` | bool | False | （你来填） |

> 提示：每个字段上方都有中文注释，把它抄进表格即可。这份表是你自己的"配置字典"，后面调参数时会反复用到。

---


## 与 JS/TS 的关键差异

| 主题 | JS/TS | Python |
| --- | --- | --- |
| 常量 | const 禁止重新赋值给绑定 | 大写名称只是常量命名约定；`typing.Final` 提供静态检查提示 |
| 块作用域 | let/const 有块级作用域 | 普通 if/for 不创建独立的局部作用域 |
| 具名导入 | ESM 的导入是 live binding，不能直接重新赋值 | `from module import name` 将当前对象绑定到本模块名称；原模块重新绑定该名称时不会同步更新 |
| 相对导入 | 通常按模块文件路径定位 | 前导点表示包层级；直接运行包内文件时可能没有父包上下文 |
| 环境变量 | process.env 中值一般为字符串或 undefined | os.getenv 返回字符串或默认值（未指定时为 None）；数字需要转换 |

**行为对照**：

```javascript
const names = []
names.push('Ada')
if (true) {
  let port = 29400
}
console.log(names.length, typeof port)
```

```python
NAMES = []
NAMES.append("Ada")
if True:
    port = 29400
print(len(NAMES), port)
```

JS 输出 `1 undefined`；Python 输出 `1 29400`。Python 的 `NAMES = []` 重新赋值也合法；JS 的 `names = []` 会抛 TypeError。

**Studio 易错点**：配置常量通常依靠约定和冻结的数据类保护。环境变量 "false" 或 "0" 都是非空字符串，直接用 bool 转换会得到 True；应按项目规定解析。

**回顾练习**：解释为什么 `from ..config import Settings` 需要包上下文，以及为什么不能仅凭大写名称认定配置完全不可变。

---

## 八、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能说出变量与常量的区别，以及 Python 里常量怎么约定；
- [ ] 能区分 `import os` 和 `from pathlib import Path` 两种写法；
- [ ] 能解释 `from ..config import Settings` 中 `..` 的含义；
- [ ] 能说出 `os.getenv("STUDIO_PORT", "29400")` 在做什么；
- [ ] 完成配置字段中文注释对照表（至少填 10 个字段）。

---

## 九、下一课预告

**第 03 课｜数据类型与变量**：系统学习 `int`、`str`、`bool`、`Path`、`str | None` 等类型，理解类型注解和"可变/不可变"，并用 Python 交互环境复现 `Settings` 的字段。
