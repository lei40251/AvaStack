# AvaStack Studio 学习计划

> 一条"项目驱动的 Python 学习路线"：以 Studio 模块的真实代码为教材，零基础起步，最终做到**能读懂、能修改项目**，同时**系统掌握 Python 编程**。

> **当前进度（2026-12-19）**：已完成第 01–09 课（阶段二结业，阶段三进阶机制进行中）；**下一课：第 10 课**。换设备或新会话如何继续，见 [README.md](README.md)。

---

## 一、这份计划为谁而写

| 项目 | 内容 |
| --- | --- |
| 学员起点 | Python 零基础（变量、函数、类尚未系统学习） |
| 学员终点 | 独立读懂 Studio 主流程，能定位问题、改配置、加小功能；掌握 Python 核心语法与工程常用特性 |
| 主线教材 | `services/studio/` 的真实源码 + 项目已有文档 |
| 学习节奏 | 一课一课推进，讲练结合，每课有明确验收标准 |
| 交付形式 | 先给完整大纲与第一课讲义，之后逐课互动授课、逐课生成讲义 |

---

## 二、设计思路

四条原则贯穿全部课程：

1. **项目驱动**：每个 Python 知识点都绑定到 Studio 里的一段真实代码。学变量就看 `config.py` 的配置字段，学异步就看 `conversation.py` 的回复流水。不学"没有落点的语法"。
2. **双线并进**：一条线是 Python 语言能力（语法 → 进阶 → 工程），另一条线是项目架构认知（模块 → 链路 → 改造）。两条线在每课交汇。
3. **螺旋上升**：先建立全局地图（知道整体在做什么），再逐模块深入（知道每段代码在做什么），最后动手改造（能让自己写的代码跑起来）。
4. **JS 对照迁移**：学习者有前端开发背景、熟悉 JavaScript。每课先给出对应 JS 写法作类比，再讲 Python 实现，用已有知识迁移而非从零理解。完整对照见 [js-python-cheatsheet.md](js-python-cheatsheet.md)，逐课补充。异步部分与 JS 的 async/await 几乎一一对应，是重点优势。

---

## 三、课程地图（5 阶段 · 20 课）

| 阶段 | 课次 | 主题 | Python 知识点 | Studio 代码锚点 |
| --- | --- | --- | --- | --- |
| **一、入门与全局** | 01 | 项目全景与学习地图 | Python 是什么、环境确认 | `__main__.py`、`README.md` |
| | 02 | 读懂第一个文件 | 变量、常量、import、模块 | `config.py` 开篇 |
| **二、Python 基础** | 03 | 数据类型与变量 | int/str/bool/Path、类型注解 | `Settings` 字段 |
| | 04 | 列表、字典、元组、集合 | 容器与索引 | `build_tts_settings()`、协议消息 |
| | 05 | 函数与参数 | 参数、返回值、作用域 | `build_tts_settings()`、`get_session()` |
| | 06 | 类与对象 | self、`__init__`、实例方法 | `StudioApp`、`Session` |
| | 07 | 控制流与异常 | if/else、raise、try/except | `protect()` 中间件 |
| **三、进阶与核心机制** | 08 | 装饰器与 dataclass | `@dataclass`、`@` 语法、`replace` | `Settings`、`@web.middleware` |
| | 09 | 异步编程基础 | async/await、事件循环 | `lifespan()` |
| | 10 | 并发与任务编排 | `TaskGroup`、`create_task` | `Conversation.stream_reply()` |
| | 11 | 队列与流式流水线 | `asyncio.Queue`、生产者消费者 | 分句 TTS 流水线 |
| | 12 | 上下文管理与资源生命周期 | `async with`、`yield`、`finally` | `lifespan()`、`ClientSession` |
| **四、Studio 模块实战** | 13 | 协议、接口与组合 | Protocol、依赖注入 | `MediaConnection`、`ModelClients` |
| | 14 | api 模块 | 路由、WebRTC 信令、SDP | `app.py`、`webrtc.py` |
| | 15 | session 模块 | 状态机、并发上限、轮次 | `session.py`、`audio_input.py`、`turn.py` |
| | 16 | providers 模块 | 流式分句、异常传递 | ASR/LLM/TTS/Renderer 客户端 |
| | 17 | renderer + media 模块 | 缓冲、帧调度、取帧 | `reply_stream.py`、`playback.py`、`tracks.py` |
| | 18 | rtc / sip / avatar / diagnostics / web | 媒体协议、诊断、前端 | `rtc/`、`sip/`、`avatar/`、`diagnostics/`、`web/` |
| **五、动手改造** | 19 | 跑起来、看日志、调配置 | 运行与调试 | 本地运行、trace 诊断、参数对比 |
| | 20 | 完成一次真实改造 | 综合应用 | 加接口 / 改话术 / 换音色 / 加日志 |

---

## 四、逐课详情

### 阶段一 · 入门与全局

**第 01 课｜项目全景与学习地图**
- 目标：说清 Studio 在做什么、一轮语音对话经过哪些环节、Python 在其中的角色。
- Python 知识点：Python 是什么、为什么适合做这类服务、环境确认（`python --version`）。
- 代码锚点：`__main__.py`、`README.md`、`docs/architecture.md`。
- 动手任务：确认本机 Python 可用；在项目里找到 studio 模块；读懂 6 行的 `__main__.py`。
- 验收：能口述一轮对话的 5 个环节（采集 → 识别 → 生成 → 合成/渲染 → 回传）。

**第 02 课｜读懂第一个文件**
- 目标：理解变量、常量、import 与模块的概念，能读懂 `config.py` 开头。
- Python 知识点：变量与赋值、常量命名、`import`、包与相对导入。
- 代码锚点：`config.py` 开篇、`__init__.py`。
- 动手任务：给 `config.py` 的字段做一份"中文注释对照表"。
- 验收：能解释 `from ..config import Settings` 的含义。

### 阶段二 · Python 基础

**第 03 课｜数据类型与变量**
- 目标：掌握 Python 基本类型，理解类型注解。
- Python 知识点：`int`、`str`、`bool`、`Path`、`str | None`、可变与不可变。
- 代码锚点：`Settings` 的字段定义（`port: int`、`server_turn_url: str | None`）。
- 动手任务：用 Python 交互环境复现 `Settings` 的几种字段类型。
- 验收：能说出 `str | None` 的含义及 `frozen=True` 的作用。

**第 04 课｜列表、字典、元组、集合**
- 目标：掌握四种容器，知道何时用哪种。
- Python 知识点：索引、键值对、遍历、推导式。
- 代码锚点：`build_tts_settings()` 返回的字典、协议消息结构。
- 动手任务：写一个函数返回"引擎名 → 配置"的字典。
- 验收：能解释 `tts_settings = {"melo": settings}` 为什么用字典。

**第 05 课｜函数与参数**
- 目标：掌握函数定义、参数、返回值、作用域。
- Python 知识点：位置/关键字参数、默认参数、返回值、`*args`/`**kwargs` 初步。
- 代码锚点：`build_tts_settings()`、`get_session()`。
- 动手任务：改造 `build_tts_settings()`，增加一个引擎分支。
- 验收：能独立写出带默认参数的函数并调用。

**第 06 课｜类与对象**
- 目标：理解面向对象，能读懂类的定义与实例化。
- Python 知识点：`class`、`self`、`__init__`、实例属性、方法。
- 代码锚点：`StudioApp`、`Session`。
- 动手任务：仿照 `StudioApp` 写一个管理"会话列表"的小类。
- 验收：能解释 `self.sessions = SessionManager(...)` 在做什么。

**第 07 课｜控制流与异常**
- 目标：掌握条件判断与异常处理，理解服务的防御式写法。
- Python 知识点：`if/elif/else`、`raise`、`try/except/finally`、异常链。
- 代码锚点：`protect()` 里的 `raise web.HTTPForbidden`、`get_session()` 的 404。
- 动手任务：给一段代码加上异常捕获并返回友好提示。
- 验收：能说明 `raise ... from None` 的作用。

### 阶段三 · 进阶与核心机制

**第 08 课｜装饰器与 dataclass**
- 目标：理解 `@` 语法与数据类，这是读 Studio 代码的关键门槛。
- Python 知识点：装饰器原理、`@dataclass(frozen=True)`、`dataclasses.replace`。
- 代码锚点：`Settings`、`@web.middleware`、`build_tts_settings()` 里的 `replace()`。
- 动手任务：写一个 `@dataclass` 配置类并用 `replace()` 派生变体。
- 验收：能解释为什么配置对象要"不可变"。

**第 09 课｜异步编程基础**
- 目标：理解 async/await 与事件循环，这是 Studio 的核心机制。
- Python 知识点：协程、`async def`、`await`、事件循环、同步 vs 异步。
- 代码锚点：`app.py` 的 `lifespan()`。
- 动手任务：把一段顺序执行改成 `asyncio.gather` 并发。
- 验收：能说清 `await` 时发生了什么。

**第 10 课｜并发与任务编排**
- 目标：掌握结构化并发，理解 Studio 如何同时跑多路流水。
- Python 知识点：`asyncio.TaskGroup`、`create_task`、任务取消。
- 代码锚点：`Conversation.stream_reply()` 的 `async with asyncio.TaskGroup()`。
- 动手任务：用 `TaskGroup` 编排 3 个并发任务并观察输出顺序。
- 验收：能解释为什么 `TaskGroup` 比裸 `create_task` 更安全。

**第 11 课｜队列与流式流水线**
- 目标：理解生产者-消费者模型，这是"边生成边播报"的关键。
- Python 知识点：`asyncio.Queue`、`put`/`get`、`None` 哨兵、背压。
- 代码锚点：`stream_reply()` 的 `sentences` 与 `pcm` 队列。
- 动手任务：写一个"生产句子 → 消费合成"的双队列小例子。
- 验收：能画出 ASR→LLM→TTS→渲染的流水线图。

**第 12 课｜上下文管理与资源生命周期**
- 目标：理解资源如何安全创建与释放。
- Python 知识点：`with`/`async with`、`__aenter__`/`__aexit__`、`yield`、`finally`。
- 代码锚点：`lifespan()` 的 `async with aiohttp.ClientSession(...)` 与 `try/finally`。
- 动手任务：写一个异步上下文管理器管理"连接"。
- 验收：能说明退出时"先关会话再关连接池"的原因。

### 阶段四 · Studio 模块实战

**第 13 课｜协议、接口与组合**
- 目标：理解模块解耦方式。
- Python 知识点：Protocol/鸭子类型、抽象、组合优于继承、依赖注入。
- 代码锚点：`MediaConnection` 协议、`ModelClients` 的组合式封装。
- 动手任务：为一个假连接实现 `MediaConnection` 协议。
- 验收：能说清协议与继承的区别。

**第 14 课｜api 模块**
- 目标：理解 HTTP 与 WebRTC 信令入口。
- Python 知识点：路由注册、中间件、请求对象、SDP 协商概念。
- 代码锚点：`app.py`、`webrtc.py` 的 `offer()`。
- 动手任务：跟踪一次 `/api/rtc` 请求从路由到会话创建的路径。
- 验收：能画出"浏览器 → Studio → 媒体轨"的建连流程。

**第 15 课｜session 模块**
- 目标：理解会话、轮次、音频输入与打断。
- Python 知识点：状态管理、并发上限、回调、`asyncio.shield`。
- 代码锚点：`session_manager.py`、`session.py`、`audio_input.py`、`turn.py`、`conversation.py`。
- 动手任务：跟踪 `receive()` 到 `process_turn()` 的完整调用链。
- 验收：能说出"打断"时新旧任务各自发生什么。

**第 16 课｜providers 模块**
- 目标：理解模型服务客户端与异常传递。
- Python 知识点：WebSocket/HTTP 客户端、流式分句、`ProviderError`。
- 代码锚点：`asr_client.py`、`llm_client.py`、`tts_client.py`、`renderer_client.py`。
- 动手任务：为某个客户端写一个"假服务"回应，验证解析逻辑。
- 验收：能说清 ASR 结果格式与 TTS 输入格式。

**第 17 课｜renderer + media 模块**
- 目标：理解口型画面如何与音频配对并回传。
- Python 知识点：帧调度、缓冲、时间戳、取帧接口。
- 代码锚点：`reply_stream.py`、`direct_stream.py`、`playback.py`、`tracks.py`。
- 动手任务：跟踪一帧视频从渲染器到 `StudioTrack.recv()` 的路径。
- 验收：能解释"播放缓冲目标 320ms / 560ms"的含义。

**第 18 课｜rtc / sip / avatar / diagnostics / web**
- 目标：补齐全景，理解传输、电话接入、素材、诊断与前端。
- Python 知识点：RTP/RTCP 概念、可选依赖、文件与路径、前端协作。
- 代码锚点：对应五个子目录 + `docs/studio.md`。
- 动手任务：选一个子模块，写一份"模块职责 + 关键类"笔记。
- 验收：能说出每个子模块解决的问题。

### 阶段五 · 动手改造

**第 19 课｜跑起来、看日志、调配置**
- 目标：让项目真正跑起来，学会用诊断定位问题。
- Python 知识点：运行方式、日志、trace、环境变量配置。
- 代码锚点：`README.md` 快速启动、`docs/trace-schema.md`、`diagnostics/`。
- 动手任务：本地启动 Studio，改一个配置参数，对比行为差异。
- 验收：能从 trace 里找到一轮对话各阶段耗时。

**第 20 课｜完成一次真实改造**
- 目标：独立交付一个小改动，形成闭环。
- Python 知识点：综合应用、测试、版本管理。
- 代码锚点：自选一个模块 + `tests/`。
- 动手任务：从四个方向任选其一——加一个 API / 改一句播报话术 / 换一个音色 / 加一条日志，并完成验证。
- 验收：改动能运行、有测试或日志佐证、能说清改动影响范围。

---

## 五、环境与准备

| 项目 | 现状 | 课程中的用法 |
| --- | --- | --- |
| Python | 本机 3.13.14 可用 | 基础阶段直接用它做练习 |
| 项目运行 | 需 Python 3.12 + Docker/模型 | 阶段五按需准备，前期不阻塞 |
| 编辑器 | 任意（推荐 VS Code） | 用来打开 `services/studio/` 源码 |
| 已有文档 | `docs/studio.md`、`services/studio/README.md` | 作为每课的查阅手册 |

> 说明：基础阶段不要求把整个项目跑起来，避免环境准备打断学习节奏。等 Python 与核心机制学扎实后，再进入阶段五的实机运行。

---

## 六、授课方式

每一课按固定流程推进，确保"学懂"而非"看过"：

1. **讲解**：我讲清本课概念，并对照真实代码逐行解释。
2. **演示**：演示关键代码怎么跑、怎么改。
3. **动手**：你完成本课的小任务（我会给出具体步骤）。
4. **答疑**：你提出问题，我针对性解答。
5. **验收**：用本课的验收标准检查，通过后再进入下一课。

讲义将随授课逐课生成，存放在 `docs/course/lesson-XX.md`，方便随时回看。第一课讲义已备好。

---

## 七、里程碑

- **第 07 课**：Python 基础通关，能独立写函数、类、异常处理。
- **第 12 课**：掌握 Studio 核心机制，能读懂异步并发代码。
- **第 18 课**：全模块认知建立，能说清任意模块职责。
- **第 20 课**：完成一次真实改造，达成"能改项目 + 掌握 Python"目标。

---

## 八、如何开始

直接说"开始第 1 课"，我就按讲义带你学；也可以指定任意课次，或就某一处代码提问。
