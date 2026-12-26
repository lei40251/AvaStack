# AvaStack Studio 学习计划

> **定稿范围**：5 阶段、22 课；第 13、14、18 课建议各分 3 次授课。第 01–22 课讲义均已完成整体复核并定稿，可直接用于授课；学习时按实际进度记录答疑、练习及验收。

> **源码同步**：讲义以统一 FunASR 会话级长连接识别提交 `18fc28f` 为当前架构依据，所有对话自动分段，原声直驱独立。同步源码不调整学员学习进度。

> 一条"项目驱动的 Python 学习路线"：以 Studio 模块的真实代码为教材，零基础起步，最终做到**能读懂、能修改项目**，同时**系统掌握 Python 编程**。

> **当前进度（2026-12-23）**：已完成第 01–09 课。第 10～12 课讲解及随堂练习已结束。[第 10 课独立编程验收](lesson-10.md#final-check)待完成，[第 11 课动手与验收](lesson-11.md#practice)暂缓，[第 12 课动手与验收](lesson-12.md#practice)待完成。新课从第 13 课 A 部分开始。换设备或新会话如何继续，见 [README.md](README.md)。

---

## 一、这份计划为谁而写

| 项目 | 内容 |
| --- | --- |
| 学员起点 | Python 零基础（变量、函数、类尚未系统学习） |
| 学员终点 | 独立读懂 Studio 主流程，能定位问题、改配置、加小功能；掌握 Python 核心语法与工程常用特性 |
| 主线教材 | `services/studio/` 的真实源码 + 项目已有文档 |
| 学习节奏 | 一课一课推进，讲练结合，每课有明确验收标准 |
| 交付形式 | 提供完整大纲和 22 课讲义，按课互动授课、验证练习、记录验收 |

---

## 二、设计思路

四条原则贯穿全部课程：

1. **项目驱动**：每个 Python 知识点都绑定到 Studio 里的一段真实代码。学变量就看 `config.py` 的配置字段，学异步就看 `conversation.py` 的回复流水。不学"没有落点的语法"。
2. **双线并进**：一条线是 Python 语言能力（语法 → 进阶 → 工程），另一条线是项目架构认知（模块 → 链路 → 改造）。两条线在每课交汇。
3. **螺旋上升**：先建立全局地图（知道整体在做什么），再逐模块深入（知道每段代码在做什么），最后动手改造（能让自己写的代码跑起来）。
4. **JS 对照迁移**：学习者有前端开发背景、熟悉 JavaScript。每课在各概念的讲解中穿插对应的 JS 写法和 Python 实现，用已有知识迁移而非从零理解。完整对照见 [js-python-cheatsheet.md](js-python-cheatsheet.md)，逐课补充。JS 的 Promise、async/await、ReadableStream 和 TypeScript 接口是迁移起点；第 10 课起重点比较 Python 的协程启动、任务取消、结构化并发、异步生成器及资源清理语义。

---

## 三、课程地图（5 阶段 · 22 课）

| 阶段 | 课次 | 主题 | Python 知识点 | Studio 代码锚点 |
| --- | --- | --- | --- | --- |
| **一、入门与全局** | 01 | 项目全景与学习地图 | Python 是什么、环境确认 | `__main__.py`、`README.md` |
| | 02 | 读懂第一个文件 | 变量、常量、import、模块 | `config.py` 开篇 |
| **二、Python 基础** | 03 | 数据类型与变量 | int/float/str/bool/Path、运算、类型注解 | `Settings` 字段 |
| | 04 | 列表、字典、元组、集合 | 容器、索引、切片、集合运算 | `build_tts_settings()`、协议消息 |
| | 05 | 函数与参数 | 参数解包、返回值、作用域与闭包 | `build_tts_settings()`、`get_session()` |
| | 06 | 类与对象 | self、`__init__`、实例方法 | `StudioApp`、`Session` |
| | 07 | 控制流与异常 | if/else、for/while、raise、try/except | `protect()` 中间件 |
| **三、进阶与核心机制** | 08 | 装饰器与 dataclass | `@dataclass`、`@` 语法、`replace` | `Settings`、`@web.middleware` |
| | 09 | 异步编程基础 | async/await、事件循环 | `lifespan()` |
| | 10 | 并发与任务编排 | Task、TaskGroup、Future、取消、超时 | `Turn`、`ASRClient.stream_recognize()`、`Conversation.stream_reply()` |
| | 11 | 异步生成器与流式流水线 | 迭代器、生成器、async for、Queue、背压 | `llm_client.py`、`stream_reply()` |
| | 12 | 上下文管理与资源生命周期 | async with、try/finally、异步清理 | `lifespan()`、`ClientSession` |
| | 13 | Python 并发模型与 GIL | 线程、进程、GIL、执行器、对象引用与 GC | `renderer/direct_stream.py`、`renderer/wav2lip_renderer.py` |
| **四、Studio 模块实战** | 14 | 协议、依赖注入与单元测试 | Protocol、泛型、对象拷贝、特殊方法、pytest | `MediaConnection`、`ModelClients`、`tests/unit/` |
| | 15 | API 与浏览器建连 | aiohttp、json、TypedDict、SDP offer/answer | `api/app.py`、`api/webrtc.py`、`web/client.js` |
| | 16 | session 与对话打断 | 状态、Future、Event、shield、任务生命周期 | `session.py`、`audio_input.py`、`turn.py`、`conversation.py` |
| | 17 | providers 与流式模型调用 | HTTP/WebSocket、二进制处理、流解析、异常 | ASR/LLM/TTS/Renderer 客户端 |
| | 18 | renderer、media 与 avatar | NumPy、PCM、音视频帧、缓冲、时间戳、素材 | `reply_stream.py`、`direct_stream.py`、`playback.py`、`tracks.py`、`avatar/` |
| | 19 | WebRTC 与 RTP 媒体传输 | struct、字节序、RTP/RTCP、ICE、媒体诊断 | `rtc/connection.py`、`rtc/`、`docs/reports/media-integration.md` |
| | 20 | SIP 电话接入 | SIP/SDP、信令与媒体、会话清理 | `sip/signaling.py`、`sip/media.py`、`docs/sip.md` |
| **五、动手改造** | 21 | 运行、日志与故障定位 | 虚拟环境、依赖、日志、trace、性能分析 | `diagnostics/`、`docs/diagnostics.md`、`tests/` |
| | 22 | 独立完成一次真实改造 | 需求、调用链、实现、测试和回归 | 自选模块 + 对应测试 |

---

## 四、逐课详情

### 阶段一 · 入门与全局

**第 01 课｜项目全景与学习地图**
- 目标：说清 Studio 在做什么、一轮语音对话经过哪些环节、Python 在其中的角色。
- Python 知识点：Python 是什么、为什么适合做这类服务、环境确认（`python --version`）。
- 代码锚点：`__main__.py`、`README.md`、`docs/README.md`。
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
- Python 知识点：`int`、`float`、`str`、`bool`、`Path`、`str | None`、数字运算、f-string、可变与不可变。
- 代码锚点：`Settings` 的字段定义（`port: int`、`server_turn_url: str | None`）。
- 动手任务：用 Python 交互环境复现 `Settings` 的几种字段类型。
- 验收：能说出 `str | None` 的含义及 `frozen=True` 的作用。

**第 04 课｜列表、字典、元组、集合**
- 目标：掌握四种容器，知道何时用哪种。
- Python 知识点：索引、切片、键值对、哈希键、遍历、集合运算、推导式。
- 代码锚点：`build_tts_settings()` 返回的字典、协议消息结构。
- 动手任务：写一个函数返回"引擎名 → 配置"的字典。
- 验收：能解释 `tts_settings = {"melo": settings}` 为什么用字典。

**第 05 课｜函数与参数**
- 目标：掌握函数定义、参数、返回值、作用域。
- Python 知识点：位置/关键字参数、默认参数、返回值、`*args`/`**kwargs`、参数解包、LEGB 与闭包初步。
- 代码锚点：`build_tts_settings()`、`get_session()`。
- 动手任务：在独立练习中仿写 `build_tts_settings()`，增加一个引擎分支并验证配置派生。
- 验收：能独立写出带默认参数的函数并调用。

**第 06 课｜类与对象**
- 目标：理解面向对象，能读懂类的定义与实例化。
- Python 知识点：`class`、`self`、`__init__`、实例属性、方法。
- 代码锚点：`StudioApp`、`Session`。
- 动手任务：仿照 `StudioApp` 写一个管理"会话列表"的小类。
- 验收：能解释 `self.sessions = SessionManager(...)` 在做什么。

**第 07 课｜控制流与异常**
- 目标：掌握条件判断与异常处理，理解服务的防御式写法。
- Python 知识点：`if/elif/else`、`for`/`while`、`break`/`continue`、`raise`、`try/except/else/finally`、自定义异常与异常链。
- 代码锚点：`protect()` 里的 `raise web.HTTPForbidden`、`get_session()` 的 404。
- 动手任务：给一段代码加上异常捕获并返回友好提示。
- 验收：能说明 `raise ... from None` 的作用。

### 阶段三 · 进阶与核心机制

**第 08 课｜装饰器与 dataclass**
- 目标：理解 `@` 语法与数据类，这是读 Studio 代码的关键门槛。
- Python 知识点：装饰器原理、functools.wraps、`@dataclass(frozen=True)`、`field(default_factory=...)`、`dataclasses.replace`。
- 代码锚点：`Settings`、`@web.middleware`、`build_tts_settings()` 里的 `replace()`。
- 动手任务：写一个 `@dataclass` 配置类并用 `replace()` 派生变体。
- 验收：能解释为什么配置对象要"不可变"。

**第 09 课｜异步编程基础**
- 目标：理解 async/await 与事件循环，这是 Studio 的核心机制。
- Python 知识点：协程函数与协程对象、`async def`、`await`、事件循环、同步 vs 异步；认识含 yield 的异步生成器生命周期钩子。
- 代码锚点：`app.py` 的 `lifespan()`。
- 动手任务：把一段顺序执行改成 `asyncio.gather` 并发。
- 验收：能说清 `await` 时发生了什么。

**第 10 课｜并发与任务编排**
- 目标：区分协程对象、Task 和 Future，理解 Studio 并发任务的启动、等待、失败和取消。
- JS 迁移：对照调用 async 函数、Promise.all、AbortController；特别练习 Python 调用协程函数后仍需 await 或调度，以及 TaskGroup 的失败传播。
- Python 知识点：`asyncio.create_task`、`gather`、`TaskGroup`、`CancelledError`、`ExceptionGroup` 与 `except*`（认识异常组及选择性捕获）、`asyncio.wait_for`。
- 代码锚点：`Turn.__init__()` 中的 Future 和定时器、`ASRClient.stream_recognize()` 中的 TaskGroup 和超时、`Conversation.stream_reply()` 中的回复流水任务。
- 动手任务：用模拟 LLM、TTS、播放任务复习前 9 课知识，再分别模拟正常完成、一个任务失败、外部取消，观察各任务的 finally。
- 验收：能独立写出并发示例，并解释哪个任务被取消、异常组在哪里传播、资源何时释放；能区分单轮 15 秒计时器与 ASR 关闭输入后的 3 秒截止时间。

**第 11 课｜异步生成器与流式流水线**
- 目标：读懂增量生成、分句、合成和播放如何协同。
- JS 迁移：AsyncGenerator、for await...of、ReadableStream 的拉取与背压。
- Python 知识点：可迭代对象与迭代器、`iter`、`next`、`StopIteration`、`__iter__`、`__next__`、生成器与 `yield`、惰性求值、异步生成器、`async for`、`asyncio.Queue`、有界队列、None 哨兵。
- 代码锚点：`LLMClient._reply_chunks()`、`queue_reply_sentences()`、`Conversation.stream_reply()` 的 sentences 和 pcm 队列。
- 动手任务：先编写逐段产出文本的同步生成器，并对照列表一次性构建；再改为异步生成器，构建模拟 LLM 分片 → 分句 → TTS → 消费的流水线，加入慢消费者，观察队列满时的行为，并验证正常结束。
- 验收：能区分 iterable、iterator 和 generator，解释惰性求值与异步迭代的区别；能画出实际流水线，解释首个输出、背压和结束机制。

**第 12 课｜上下文管理与资源生命周期**
- 目标：理解 Studio 启动、运行和关闭时资源的归属与清理顺序。
- JS 迁移：组件生命周期、try/finally 和连接关闭；关注 Python 上下文管理器的退出语义。
- Python 知识点：`with`、`async with`、`__aenter__`、`__aexit__`、`contextlib.asynccontextmanager`、`try/finally`，文本及二进制文件的 `with open(...)`、编码和关闭。
- 代码锚点：`StudioApp.lifespan()`、aiohttp ClientSession 和 session 清理。
- 动手任务：先用 with 读取一个小型文本或二进制文件，验证异常时也关闭文件；再模拟共享 HTTP 连接及多个会话，分别验证正常退出、初始化失败和运行中取消。
- 验收：能说明资源由谁创建、何时关闭，并理解为何先关闭使用连接的会话，再释放共享连接。

**第 13 课｜Python 并发模型与 GIL**
- 目标：在已经掌握协程的基础上，理解线程和进程的执行与资源模型，并能根据 Studio 中的实际工作选择合适的并发方式。
- JS 迁移：对照 Event Loop、Web Worker 和 Node.js Worker Threads，理解事件循环、独立执行单元和数据传递的差异。
- Python 知识点：I/O 密集与 CPU 密集任务、`threading.Thread`、共享内存与 Lock、`multiprocessing.Process`、进程隔离与进程间通信、`concurrent.futures` 的线程池和进程池、`asyncio.to_thread()`、GIL。理解常规 CPython 中 GIL 对纯 Python CPU 密集型线程的限制，以及阻塞 I/O、释放 GIL 的原生扩展和可选 free-threaded 构建的区别。补充对象引用与生命周期、CPython 引用计数、循环引用与垃圾回收（gc），理解长生命周期服务中持有对象引用及缓冲区累积的影响。
- 代码锚点：`renderer/direct_stream.py`、`renderer/wav2lip_renderer.py`，结合第 10–12 课的异步对话流水线，分析其中的 I/O、CPU/GPU 运算和阻塞边界。
- 动手任务：在独立 Python 脚本中比较协程、线程、进程对模拟 I/O 与纯 Python CPU 任务的执行效果；使用 `if __name__ == "__main__":` 保护进程入口；用 `asyncio.to_thread()` 调用阻塞函数，观察事件循环是否仍能响应；通过一个共享计数示例理解锁的作用；再构造对象的多处引用和循环引用，观察释放前后的行为，使用有界与无界容器对比缓冲区增长。
- 验收：能解释协程、线程与进程的调度、内存和资源成本，描述 GIL 的影响，根据网络请求、PCM 运算和模型推理的实际性质选择合适的执行方式，并说明如何避免阻塞事件循环；能解释对象何时可能被回收、为什么持有引用会影响内存占用，以及垃圾回收与进程内存下降的区别。

- 分次授课（仍计为第 13 课，建议 3 次）：
  1. **13A · 线程与进程**：从 I/O 与 CPU 密集型任务出发，学习线程、共享内存与锁、进程隔离、进程间通信和进程入口保护。练习用线程和进程处理模拟任务，能解释共享状态与数据传递。
  2. **13B · GIL 与并发方式选择**：学习常规 CPython 的 GIL、原生扩展与 free-threaded 构建的区别、线程池、进程池和 `asyncio.to_thread()`。练习比较协程、线程和进程的响应与执行效果，并阅读 Studio 真实解码或推理调用。验收时能说明选择依据及事件循环的阻塞边界。
  3. **13C · 内存管理与生命周期**：学习对象引用、引用计数、循环引用、gc 与缓冲区增长。练习观察共享引用、循环引用及有界、无界容器，能解释对象何时可能被回收及进程内存为何不一定同步下降。
- 通过三个主题的验收和本课总验收后，进入第 14 课。

### 阶段四 · Studio 模块实战

**第 14 课｜协议、依赖注入与单元测试**
- 目标：读懂模块之间的契约，开始使用项目已有测试验证 Python 代码。
- JS/TS 迁移：结构类型、interface、依赖注入、Jest/Vitest 中的替身和断言。
- Python 知识点：`Protocol`、组合、`Generic`、`TypeVar`、类型提示与运行时行为；可变对象、别名、`copy.copy` 和 `copy.deepcopy`；类属性和实例属性、继承与 `super()`、`classmethod` / `staticmethod`、`__repr__`、`__eq__` 等特殊方法；pytest、fixture、fake/mock，按项目现有用法学习异步测试。
- 代码锚点：`MediaConnection`、`ModelClients`、`tests/unit/test_model_clients.py`、`test_session_manager.py`。
- 动手任务：为一个接口编写 fake，实现一个可运行的单元测试，先想清预期结果再执行；用嵌套配置对象验证共享引用、浅拷贝与深拷贝的差异，并练习为简单容器编写泛型类型注解。
- 验收：能追踪依赖来源，解释类型约束与对象共享的影响，区分对象身份与相等判断，在不启动模型服务的情况下独立运行并理解一个相关测试。

- 分次授课（仍计为第 14 课，建议 3 次）：
  1. **14A · 类型系统、协议与依赖注入**：利用 TypeScript 经验学习 Protocol、Generic、TypeVar、组合与依赖注入，追踪 MediaConnection 与 ModelClients 的依赖。练习为简单容器添加泛型和为接口编写 fake，能区分类型约束与运行时行为。
  2. **14B · 对象语义与特殊方法**：学习对象身份、相等判断、可变性、别名、浅拷贝、深拷贝、类属性与实例属性、继承与 super()、classmethod/staticmethod、`__repr__` 和 `__eq__`。练习用嵌套配置对象观察浅拷贝与深拷贝的影响，能解释如何避免意外共享状态。
  3. **14C · pytest 单元测试**：对照 Jest/Vitest，先按项目说明准备兼容的解释器、虚拟环境和测试依赖，再学习断言、fixture、fake/mock 及项目现有的异步测试方式。练习复用前两次的接口与对象示例，独立运行一个项目相关测试，并验证正常与错误路径。
- 通过三个主题的验收和本课总验收后，进入第 15 课。

**第 15 课｜API 与浏览器建连**
- 目标：利用已有前端经验，把浏览器请求、后端路由、会话和 WebRTC 建连串起来。
- JS 迁移：fetch、RTCPeerConnection、HTTP 状态码和异步事件。
- Python 知识点：aiohttp 路由、中间件、request/response、`json` 序列化/反序列化、`TypedDict` 描述请求数据结构、运行时参数验证。
- 代码锚点：`api/app.py`、`api/webrtc.py`、`web/client.js`。
- 动手任务：从浏览器发出的 offer 跟踪到 Python handler，再到 session 和 answer；为示例请求定义 TypedDict，区分类型检查与运行时验证，用一个小测试验证错误请求的响应。
- 验收：能画出前后端建连调用链，解释 JSON 与 Python 对象之间的转换，并定位请求失败发生在哪一层。

**第 16 课｜session 与对话打断**
- 目标：理解会话管理、语音轮次、自动端点和用户打断时的任务切换。
- Python 知识点：对象状态、`asyncio.Queue` 的容量与结束标记、Future、Event、`asyncio.Lock`、`asyncio.Semaphore`（理解协程间的互斥及并发限制）、异步取消、`asyncio.shield`、异常与清理。
- 代码锚点：`session_manager.py`、`session.py`、`audio_input.py`、`turn.py`、`conversation.py`。
- 动手任务：跟踪音频输入到 `process_turn()`，画出正常回复和下一轮打断的时序图，用 fake 重现其中一个状态变化，并验证一个有界音频队列如何预留结束标记、每轮 Future 如何独立完成；用独立示例观察 Lock 与 Semaphore 对共享状态及并发上限的影响。
- 验收：能区分 session 和 turn，判断旧任务、新任务及共享资源在打断时如何处理。

**第 17 课｜providers 与流式模型调用**
- 目标：理解 Studio 如何连接 ASR、LLM、TTS 和 Renderer，并处理流式响应和异常。
- JS 迁移：fetch streaming、WebSocket、Uint8Array、网络超时。
- Python 知识点：`bytes`、`bytearray`、`memoryview`、str、编码解码、二进制分片与复制、异步迭代、回调、网络异常、`ProviderError`。
- 代码锚点：`asr_client.py` 的 `stream_recognize()`、`llm_client.py`、`tts_client.py`、`renderer_client.py`，以及模型客户端单元测试。
- 动手任务：通过 fake 响应验证一次分片解析或异常路径，跟踪输入输出数据格式；比较 bytes 切片、bytearray 拼接与 memoryview 切片的行为及适用场景。
- 验收：能解释文本如何变成 PCM，区分文本编码和二进制载荷、了解 memoryview 的共享内存边界，并定位一次模型调用失败的来源。

**第 18 课｜renderer、media 与 avatar**
- 目标：理解数字人视频生成、音视频匹配和回传过程。
- Python 知识点：NumPy ndarray 的 ndim、shape、dtype、索引切片、reshape、广播、向量化、视图与副本；PCM 与图像帧的数组表示、`pathlib.Path`、`time.monotonic` 与 `time.perf_counter`、时间戳、缓冲和帧调度。
- 代码锚点：`reply_stream.py`、`direct_stream.py`、`playback.py`、`tracks.py`、`avatar/`。
- 动手任务：追踪一帧音频和视频到媒体轨的路径，计算帧周期，观察不同缓冲条件下的播放行为；用 NumPy 对 PCM 采样或像素帧做切片、变形、增益运算并检查共享内存；使用 pathlib 阅读素材加载入口。
- 验收：能解释采样率、帧率、时间戳、播放缓冲与音视频同步的关系，读懂帧数组的 shape、dtype 及视图与复制的影响。

- 分次授课（仍计为第 18 课，建议 3 次）：
  1. **18A · NumPy 与 PCM**：学习 ndarray 的维度、形状、数据类型、索引切片、reshape、广播、向量化和视图与副本。通过 PCM 增益及帧数组练习，能解释数据形状、类型和共享内存对运算结果的影响。
  2. **18B · 数字人渲染与素材**：结合 pathlib、avatar 素材入口、音频及图像数组，跟踪 renderer 的输入输出、音频特征到视频帧的路径。练习阅读素材加载与真实渲染调用链，能说明各模块的输入输出格式。
  3. **18C · 媒体播放与音视频同步**：学习采样率、帧率、时间戳、缓冲、帧调度及 monotonic/perf_counter。练习计算帧周期、追踪音视频帧到媒体轨的路径并对比缓冲行为，能解释延迟与同步之间的关系。
- 通过三个主题的验收和本课总验收后，进入第 19 课。

**第 19 课｜WebRTC 与 RTP 媒体传输**
- 目标：从第 15 课的浏览器建连进一步理解 Studio 媒体传输与诊断。
- 知识点：ICE、SDP、DTLS-SRTP、RTP/RTCP，媒体轨与编解码；Python 的 `struct.pack`、`struct.unpack`、`unpack_from`、网络字节序、位运算和二进制字段；按项目实际实现了解丢包与反馈机制。
- 代码锚点：`rtc/connection.py`、`rtc/opus_receive.py`、`rtc/video_send.py`、`docs/reports/media-integration.md`、已有 RTP 单元测试。
- 动手任务：用 struct 和位运算构造、解析简化的 RTP 固定头部（扩展及 CSRC 按协议另行处理），核对序列号和时间戳的字节序；再结合浏览器 WebRTC 统计或项目 RTP 测试结果，区分连接异常、丢包和播放问题。
- 验收：能解释网络字节序、二进制字段和边界检查，画出信令、媒体传输、解码和播放的分层流程，并定位一个典型问题的排查入口。

**第 20 课｜SIP 电话接入**
- 目标：在理解 WebRTC 接入之后，理解电话接入如何复用 Studio 的对话与媒体能力。
- 知识点：SIP 信令、SDP、RTP、连接适配、异常与挂断清理。
- 代码锚点：`sip/signaling.py`、`sip/media.py`、`MediaConnection`、`docs/sip.md`。
- 动手任务：跟踪一次来电到 session 建立、媒体传递和挂断清理；对照 WebRTC 接入，画出双方共用的调用链。
- 验收：能区分 SIP 信令和 RTP 媒体，解释 WebRTC 与 SIP 如何接入同一套 Studio 业务逻辑。

### 阶段五 · 动手改造

**第 21 课｜运行、日志与故障定位**
- 目标：掌握实际运行、调试、测试和定位问题的工程方法。
- Python 知识点：项目入口、Python 解释器与 venv、pip、requirements 文件及 pyproject.toml 的职责（阅读项目实际依赖配置，以独立示例理解 pyproject.toml）、环境变量、logging、trace、断点与调用栈（breakpoint/pdb 或 IDE 调试器）、pytest，以及 cProfile 和 tracemalloc 的基础用法。
- 代码锚点：项目 README、`diagnostics/trace.py`、`diagnostics/statistics.py`、`docs/diagnostics.md`、`tests/`。
- 动手任务：使用与项目兼容的环境运行相关测试和可用的 Studio demo，改变一个配置参数，比较日志或 trace，并用断点观察一次调用中的参数与调用栈；对可复现的独立操作用 cProfile 分析 CPU 热点，用 tracemalloc 比较 Python 内存分配快照，区分 Python 分配与原生扩展或 GPU 内存；若完整模型不可用，使用已有 demo 或替身验证。
- 验收：能独立准备兼容环境、安装依赖并解释项目配置，能复现问题、定位延迟阶段，区分 CPU 热点与 Python 内存增长，并用日志、测试或测量验证判断。

**第 22 课｜独立完成一次真实改造**
- 目标：完成从需求到实现、验证的闭环，形成独立维护 Studio 的能力。
- Python 知识点：综合应用、测试、版本管理、错误路径及资源生命周期检查。
- 代码锚点：自选实际模块及对应测试。
- 动手任务：从实际需求中选择一个小改动（新增接口、配置项、诊断指标或可测试的会话行为），先独立分析调用链与影响范围，再实现并补充针对性验证。
- 验收：能解释设计、代码和失败路径，有运行结果或测试佐证，能通过 diff 自查改动范围。

---

## 五、环境与准备

| 项目 | 现状 | 课程中的用法 |
| --- | --- | --- |
| Python | 本机 3.13.14 可用 | 基础阶段直接用它做练习 |
| 项目运行 | 需 Python 3.12 + Docker/模型 | 第 14 课起按需准备测试环境，第 21–22 课按需运行服务 |
| 编辑器 | 任意（推荐 VS Code） | 用来打开 `services/studio/` 源码 |
| 已有文档 | `docs/course/studio.md`、`services/studio/README.md` | 作为每课的查阅手册 |

> 说明：第 10–13 课优先用独立 Python 练习；第 14 课起使用项目已有单元测试，按需要准备项目兼容的 Python 环境和依赖；第 21–22 课结合可用的 demo 或完整服务进行验证。

---

## 六、授课方式

### JavaScript / TypeScript 差异优先（第 10–22 课必用）

学员已有前端开发经验。每次授课（包括 A/B/C 分次）先识别对应 JS/TS 概念，再把可能导致错误迁移的 Python 行为作为讲解重点。

- 对熟悉且语义相近的知识简要回顾；对行为不同、Python 独有或 JS 无直接对应的机制深入讲解。
- **对照穿插在讲解过程中**：讲每个 Python 概念时，紧接着用 JS/TS 对照着讲——给出对应写法、实际或预期输出、触发条件及原因；没有直接对应时明确说明。**不设置独立的「与 JS/TS 的关键差异」章节或速览表**，对照就写在相应概念的讲解段落里。
- 每项对照回答：JS 中原有写法或思维是什么？Python 会发生什么？为什么？在 Studio 中误用会造成什么后果？
- 每课至少安排一道差异辨析或输出预测练习。经过学员独立作答、运行验证及解释之后，将发现的误区补入本课讲义和 JS/Python 速查表。
- 课程仍以 Python 和 Studio 源码为主体。只在能够帮助理解关键语义时给出对照，已有前端知识无需从基础重复教学。

后续各课优先强调的差异：

| 课次 | JS/TS 与 Python 的重点对照 |
| --- | --- |
| 10 | async 调用时机、协程与 Promise、Task 调度、取消、异常组与超时 |
| 11 | JS generator / async iterator 与 Python 迭代协议、异步生成器、队列背压 |
| 12 | try/finally、JS 资源管理与 Python with/async with、退出及异常清理 |
| 13 | Worker 与线程/进程的内存模型、GIL、取消边界、引用计数与 GC |
| 14 | TS 结构类型与 Python Protocol、运行时类型、对象身份、拷贝、特殊方法及测试 |
| 15 | JSON 与类型验证、浏览器请求和 aiohttp 服务端请求的职责 |
| 16 | Promise 与 Future、事件、锁及协程取消、shield 的语义 |
| 17 | Uint8Array/ArrayBuffer 与 bytes、bytearray、memoryview、流式编码及回调 |
| 18 | TypedArray 与 NumPy 的形状、dtype、广播、视图、拷贝以及时间单位 |
| 19 | DataView 与 struct、网络字节序、位运算和二进制边界 |
| 20 | JS 事件回调与 Python 协程、网络信令及会话资源管理 |
| 21 | npm 与 pip/venv/依赖配置、日志、测试及性能分析工具 |
| 22 | 综合对照迁移，在真实改造中说明 Python 特有的风险和验证方法 |

### 讲练与验收

每一课按固定流程推进，确保"学懂"而非"看过"：

1. **讲解**：各知识点的正文示例优先直接使用 Studio 当前源码，结合示例解释关键语句、文件位置、调用关系、运行结果及 JS/TS 差异，引导学员先想清预期再验证。仅在项目无对应实现或须隔离语言机制时，使用标明用途的独立实验。
2. **演示**：演示关键代码怎么跑、怎么改。
3. **动手**：你完成本课的小任务（我会给出具体步骤）。
4. **答疑**：你提出问题，我针对性解答。
5. **验收**：先让学员独立预测、解释或编写代码，再运行验证；记录已通过的项目与待补练习，确认本课核心能力后推进。

讲义 `docs/course/lesson-01.md` 至 `docs/course/lesson-22.md` 已全部备齐。授课时先读本课完整讲义，按大纲和讲义交互讲练，结合当前真实源码核对代码锚点；学员完成验收后再更新进度。第 13、14、18 课各建议分 3 次互动授课（A/B/C），在同一课的讲义中按主题记录进度与验收结果；全部主题及本课总验收通过后才标记整课完成，课程总数仍为 22 课。

---

## 七、里程碑

- **第 07 课**：Python 基础通关，能独立写函数、类、异常处理。
- **第 12 课**：掌握 Studio 核心机制，能读懂异步并发代码。
- **第 13 课**：能根据任务性质选择协程、线程或进程，并理解 GIL 与阻塞边界。
- **第 14 课**：能独立运行相关单元测试，使用 fake 验证模块接口。
- **第 20 课**：能追踪从 WebRTC 或 SIP 接入到语音对话及媒体回传的主链路。
- **第 22 课**：完成一次真实改造，达成"能改项目 + 掌握 Python"目标。

---

## 八、如何开始

继续新课可从[第 12 课](lesson-12.md)开始。第 10、11 课编程验收保留待补。也可以指定任意课次，或就某一处代码提问。
