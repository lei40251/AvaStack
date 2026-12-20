# 第 13 课｜Python 并发模型与 GIL

> 本课分 13A、13B、13C 三次授课。示例使用 Python 3.12/3.13，不依赖模型服务。多进程示例需要保存为可导入的 .py 文件后执行。

## 13A · 线程与进程

I/O 密集任务主要等待磁盘或网络；CPU 密集任务主要消耗计算资源。线程可在阻塞 I/O 时让其他线程工作，进程可在不同 CPU 核心运行。线程共享状态要考虑竞争，进程复制和传输大对象有成本。JS 的 I/O 并发建立在事件循环与 Promise 上，Python 对应 asyncio 事件循环与协程。多执行单元的差别更明显：JS 的 Web Worker 和 Node Worker Threads 各有自己的 JS 执行环境，通常不共享任意对象，可通过消息传递、Transferable 或共享缓冲协作，Node 也可以用 child_process 创建进程；Python 的 threading.Thread 处于同一进程，普通 Python 对象可以直接共享，而 multiprocessing.Process 通常有独立地址空间，通过 Queue、Pipe、共享内存等通信。JS 的 Worker 本身也有自己的事件循环，Python 的 join 则是同步等待，直接在 asyncio 主线程 join 会阻塞循环。

先看同一份列表在线程与进程中的共享差别。JS 同一执行环境中的列表共享引用，输出 2；跨 Worker postMessage 的普通数组通常按结构化克隆复制。Python 线程可以直接共享引用，进程默认不直接共享普通 list。

```javascript
const list = [1]
const other = list
other.push(2)
console.log(list.length)
```

```python
import threading
import multiprocessing as mp

def append_remote(values, queue):
    values.append(3)
    queue.put(values)

def main():
    values = [1]
    thread = threading.Thread(target=values.append, args=(2,))
    thread.start()
    thread.join()
    print("after thread", values)

    ctx = mp.get_context("spawn")
    queue = ctx.Queue()
    process = ctx.Process(target=append_remote, args=(values, queue))
    process.start()
    print("child", queue.get(timeout=5))
    process.join(5)
    queue.close()
    print("parent", values)

if __name__ == "__main__":
    main()
```

输出 after thread [1, 2]、child [1, 2, 3]、parent [1, 2]。spawn 会启动新解释器并导入主模块，入口保护可避免子进程再次执行创建进程的代码。传参通常要求可序列化，函数应定义在模块顶层。

### 共享状态与 Lock

**示例：项目选择共享进程内的会话状态**（[services/studio/session/session_manager.py](../../services/studio/session/session_manager.py#L15-L36)）

```python
def __init__(self, limit):
    if limit < 1:
        raise ValueError("会话上限必须为正整数")
    self.limit = limit
    self._sessions = {}
    self._leases = {}
    self._closing = {}

def create(self, connect, providers, settings, *, direct=False, video=True, lease_seconds=None):
    # 检查、创建和占用名额之间不让出事件循环，满载时不创建底层连接。
    if len(self._sessions) >= self.limit:
        raise SessionLimitReached
    if direct and not video:
        raise ValueError("直驱模式需要视频轨")
    session = Session(connect(), providers, settings, direct=direct, video=video)
    self._sessions[session.id] = session
    if lease_seconds is not None:
        self._leases[session.id] = asyncio.get_running_loop().call_later(lease_seconds, self._start_close, session.id)
    return session
```

SessionManager 将会话对象和定时器保存在同一个进程的字典中。`create()` 不含 await，单事件循环中的协程不能在检查容量和写入之间切换。多线程直接调用这一方法仍可能竞争，多进程运行则各自拥有独立字典和容量计数。读 Studio 代码时还要注意，单进程内“不让出事件循环”并不等于跨进程共享上限。

读这段 create() 时，可以想想：若部署两个各自限制 4 个会话的 Studio 进程，是否天然具有全局 4 会话限制？

```python
from threading import Lock, Thread

counter = 0
lock = Lock()

def increment():
    global counter
    for _ in range(1000):
        with lock:
            counter += 1

threads = [Thread(target=increment) for _ in range(4)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(counter)
```

输出 4000。锁保证临界区互斥，计数操作不能一般性假定为线程安全。去掉锁也可能碰巧得到正确结果，不能据此证明无竞争。

### 13A 动手与验收

- [ ] 能区分线程和进程是否共享普通对象，并解释 JS Worker 的差别。
- [ ] 运行进程示例并确认子进程修改不影响父进程；理解入口保护。
- [ ] 使用锁保护共享计数，并说明不应在锁内执行长时间阻塞操作。

## 13B · GIL 与并发方式选择

常规带 GIL 的 CPython 同一解释器内通常只有一个线程能够同时执行 Python 字节码。GIL 不是应用级的状态锁，也不意味着线程无用。阻塞 I/O 及某些 C/C++ 数值、编解码扩展可能释放 GIL；GPU 工作也有自己的执行与同步机制。Python 存在可选 free-threaded 构建，扩展兼容性与执行行为需根据实际解释器确认，不能把它当作当前项目默认环境。JS Worker 可以在不同执行环境并行运行 JS，不存在 Python 这样的同一解释器全局锁规则。理解这一点后，再看几种并发方式的实际耗时。

### 线程池、进程池和协程

```python
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor

def io_job(seconds):
    time.sleep(seconds)
    return seconds

def cpu_job(count):
    return sum(i * i for i in range(count))

async def async_io():
    await asyncio.gather(*(asyncio.sleep(0.04) for _ in range(4)))

async def async_cpu():
    async def cpu_coroutine():
        return cpu_job(300000)
    return await asyncio.gather(*(cpu_coroutine() for _ in range(4)))

def compare():
    start = time.perf_counter()
    [io_job(0.04) for _ in range(4)]
    print("serial I/O", round(time.perf_counter() - start, 3))
    start = time.perf_counter()
    asyncio.run(async_io())
    print("async I/O", round(time.perf_counter() - start, 3))
    start = time.perf_counter()
    [cpu_job(300000) for _ in range(4)]
    print("serial CPU", round(time.perf_counter() - start, 3))
    start = time.perf_counter()
    result = asyncio.run(async_cpu())
    print("async CPU", round(time.perf_counter() - start, 3), result[0])
    for pool_type in (ThreadPoolExecutor, ProcessPoolExecutor):
        with pool_type(max_workers=4) as pool:
            start = time.perf_counter()
            list(pool.map(io_job, [0.04] * 4))
            print(pool_type.__name__, "I/O", round(time.perf_counter() - start, 3))
            start = time.perf_counter()
            result = list(pool.map(cpu_job, [300000] * 4))
            print(pool_type.__name__, "CPU", round(time.perf_counter() - start, 3), result[0])

if __name__ == "__main__":
    compare()
```

耗时依机器而变。async CPU 中的普通计算函数不让出循环，因此协程不提供纯计算的并行加速；可与 serial CPU 结果直接对比。CPU 进程测试如果任务太小，创建、通信成本可抵消多核收益；限制了 CPU 配额时也可能看不到提升。增大输入并多次测量时应保持同样工作量。线程池复用线程，进程池复用进程；with 会等待并关闭执行器。

### asyncio.to_thread()

**示例：压缩视频解码为何交给线程**（[services/studio/renderer/direct_stream.py](../../services/studio/renderer/direct_stream.py#L195-L205)）

```python
payload = message.data[len(prefix):]
if self.raw_frames and payload.startswith(b"YUV1"):
    picture = unpack_low_latency_frame(payload[4:])
else:
    pictures = await asyncio.to_thread(decoder.decode, Packet(payload))
    if len(pictures) != 1:
        raise ValueError("Renderer must return one video frame per audio pair")
    picture = pictures[0]
await self.accept(pcm, picture, reply, ending, slot)
```

Renderer 响应先切出媒体载荷。YUV 原始帧走项目自身的 unpack 函数；其他载荷使用 PyAV 解码，并通过 `to_thread` 把同步调用交给工作线程。协程等待线程返回后验证帧数，再调用 accept。事件循环在等待时可以处理其他连接。

读这段解码逻辑时，可以想想：如果把第 166 行改为直接调用 `decoder.decode(Packet(payload))`，高耗时解码对其他协程有何影响？CPU 计算是否加速还取决于解码实现和 GIL。

```python
import asyncio
import time

def blocking_work():
    time.sleep(0.05)
    return "decoded"

async def ticker():
    for _ in range(3):
        await asyncio.sleep(0.01)
        print("tick")

async def main():
    result, _ = await asyncio.gather(asyncio.to_thread(blocking_work), ticker())
    print(result)

asyncio.run(main())
```

tick 可以先于 decoded 输出，说明主事件循环仍有机会处理其他任务。to_thread 返回协程，await/调度后在线程池执行工作。取消等待它的 Task 不一定终止线程中已经运行的函数；共享对象、底层库线程安全及资源生命周期仍须负责。

源码：[direct_stream.py](../../services/studio/renderer/direct_stream.py) 的 exchange() 使用 await asyncio.to_thread(decoder.decode, Packet(payload))；[wav2lip_renderer.py](../../services/studio/renderer/wav2lip_renderer.py) 的 batch()、流式 emit/prefetch 也将部分阻塞渲染或准备工作交给线程。这样避免长期占用 async 网络处理；实际收益取决于解码器、NumPy、推理运行时及设备。

### 13B 动手与验收

- [ ] 对照 JS Worker，解释 GIL 对纯 Python 运算及原生扩展的不同影响。
- [ ] 运行池性能比较和 ticker，理解测量结果不能简单推出哪一种总是更快。
- [ ] 根据网络请求、PCM 运算、阻塞解码、模型推理选择协程、线程或进程，并说明取消边界。

## 13C · 内存管理与生命周期

**示例：按数量限制的 TTS 缓存**（[services/studio/providers/tts_client.py](../../services/studio/providers/tts_client.py#L78-L85)）

```python
pcm = bytes(audio)
if self.settings.tts_cache_size:
    self.tts_cache[text] = pcm
    self.tts_cache.move_to_end(text)
    while len(self.tts_cache) > self.settings.tts_cache_size:
        self.tts_cache.popitem(last=False)
return pcm
```

PCM 收集完成后由 bytearray 转为 bytes。开启缓存时按文本保存 PCM，并把最近使用的键移到末尾；超出配置容量时淘汰旧条目。即使回复已经播放完，缓存中保留的 PCM 仍然具有引用，容量控制可限制保留的条数。

读这段缓存代码时，可以想想：容量设为 2，依次合成 A、B，再命中 A，接着合成 C；结合 synthesize 开头的缓存命中分支，哪个条目会被淘汰？

对象何时可回收，取决于引用关系。JS 通常由追踪式垃圾回收判断对象可达性，回收时间不可预测。CPython 通常还通过引用计数管理对象生命周期，并以循环 GC 处理部分不可达循环引用。别名、容器、Task 和缓存都能持有引用。del 删除一个名称或容器成员；只有引用关系允许时对象才可回收。对象被回收后，解释器分配器、原生数组或设备内存仍可能保留容量，进程 RSS 不保证立即下降。

下面用一段短代码观察引用计数、循环引用和有界容器的效果。

```python
import gc
import weakref
from collections import deque

class Item:
    pass

first = Item()
alias = first
ref = weakref.ref(first)
del first
print("still alive", ref() is not None)
del alias

gc.collect()
print("released", ref() is None)

node = Item()
node.self = node
cyclic = weakref.ref(node)
del node
gc.collect()
print("cycle released", cyclic() is None)

bounded = deque(maxlen=3)
unbounded = []
for i in range(10):
    bounded.append(i)
    unbounded.append(i)
print(list(bounded), len(unbounded))
```

常规 CPython 的预期输出为 still alive True、released True、cycle released True、[7, 8, 9] 10。GC 行为因解释器和其他引用而异，gc.collect 适合演示，日常代码通常不必每次手动回收。尽量明确资源所有者，并为流式缓冲设容量。

Studio 中 [audio_input.py](../../services/studio/session/audio_input.py) 的会话级 asyncio.Queue 最多保留 100 个音频块，并额外预留一个结束标记位置；[tts_client.py](../../services/studio/providers/tts_client.py) 的 OrderedDict 缓存按设置限制条目数。队列或缓存持续保留大量 PCM、帧引用时，应观察容量、过期清理和诊断数据（性能分析在第 21 课展开）。

### 13C 动手与验收

- [ ] 能解释引用、别名、引用计数、循环引用与 GC 的区别。
- [ ] 运行示例，解释容器留存对象及有界缓冲的效果。
- [ ] 能区分 Python 对象释放与原生/设备内存或进程 RSS 变化。

## 本课总验收

- [ ] 13A、13B、13C 分次练习和差异辨析均完成。
- [ ] 能独立设计并验证一个不阻塞事件循环的 I/O/解码示例，并解释取消及内存成本。
- [ ] 能根据任务实际性质说明并发选择与 Studio 源码依据。

下一课：协议、依赖注入与单元测试。
