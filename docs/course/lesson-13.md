# 第 13 课｜Python 并发模型与 GIL

> 本课分 13A、13B、13C 三次授课。示例使用 Python 3.12/3.13，不依赖模型服务。多进程示例必须保存为可导入的 .py 文件后执行。

## 13A · 线程与进程

### 与 JS/TS 的关键差异

| 模型 | JS/TS | Python |
| --- | --- | --- |
| I/O 并发 | 事件循环与 Promise | asyncio 事件循环与协程 |
| 多执行单元 | Web Worker / Node Worker Threads 有各自 JS 执行环境，可通过消息传递、Transferable 或共享缓冲协作 | threading.Thread 处于同一进程，普通 Python 对象可共享 |
| 隔离 | Worker 通常不共享任意对象；Node child_process 可以创建进程 | multiprocessing.Process 通常有独立地址空间，通过 Queue、Pipe、共享内存等通信 |
| 阻塞等待 | Worker 本身也有自己的事件循环 | join 是同步等待；直接在 asyncio 主线程 join 会阻塞循环 |

I/O 密集任务主要等待磁盘或网络；CPU 密集任务主要消耗计算资源。线程可在阻塞 I/O 时让其他线程工作，进程可在不同 CPU 核心运行。线程共享状态要考虑竞争，进程复制和传输大对象有成本。

```javascript
const list = [1]
const other = list
other.push(2)
console.log(list.length)
```

JS 同一执行环境中的列表共享引用，输出 2；跨 Worker postMessage 的普通数组通常会按结构化克隆复制。Python 线程可以直接共享引用，进程默认不直接共享普通 list。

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

### 与 JS/TS 的关键差异

常规带 GIL 的 CPython 同一解释器内通常只有一个线程能够同时执行 Python 字节码。GIL 不是应用级的状态锁，也不意味着线程无用。阻塞 I/O 及某些 C/C++ 数值、编解码扩展可能释放 GIL；GPU 工作也有自己的执行与同步机制。Python 存在可选 free-threaded 构建，扩展兼容性与执行行为需根据实际解释器确认，不能把它当作当前项目默认环境。JS Worker 可以在不同执行环境并行运行 JS，不存在 Python 这样的同一解释器全局锁规则。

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

### 与 JS/TS 的关键差异

JS 通常由追踪式垃圾回收判断对象可达性，回收时间不可预测。CPython 通常还通过引用计数管理对象生命周期，并以循环 GC 处理部分不可达循环引用。别名、容器、Task 和缓存都能持有引用。del 删除一个名称或容器成员；只有引用关系允许时对象才可回收。对象被回收后，解释器分配器、原生数组或设备内存仍可能保留容量，进程 RSS 不保证立即下降。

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

Studio 中 [session.py](../../services/studio/session/session.py) 以 deque(maxlen=9) 保存句首预录音；[tts_client.py](../../services/studio/providers/tts_client.py) 的 OrderedDict 缓存按设置限制条目数。队列或缓存持续保留大量 PCM、帧引用时，应观察容量、过期清理和诊断数据（性能分析在第 21 课展开）。

### 13C 动手与验收

- [ ] 能解释引用、别名、引用计数、循环引用与 GC 的区别。
- [ ] 运行示例，解释容器留存对象及有界缓冲的效果。
- [ ] 能区分 Python 对象释放与原生/设备内存或进程 RSS 变化。

## 本课总验收

- [ ] 13A、13B、13C 分次练习和差异辨析均完成。
- [ ] 能独立设计并验证一个不阻塞事件循环的 I/O/解码示例，并解释取消及内存成本。
- [ ] 能根据任务实际性质说明并发选择与 Studio 源码依据。

下一课：协议、依赖注入与单元测试。
