# 第 21 课｜运行、日志与故障定位

> 目标：独立准备项目环境、运行单元测试及可用 demo，使用日志、Trace、断点与性能分析验证问题。

## 一、与 JS/TS 的关键差异

| JS/TS | Python |
| --- | --- |
| npm/package.json 管理包及命令，node_modules 隔离项目依赖 | venv 隔离解释器环境的依赖，pip 安装包；requirements 文件描述安装需求 |
| package.json 可描述工程元数据及脚本 | pyproject.toml 可描述构建、项目元数据及工具配置，项目不一定使用它 |
| console.log / 调试器 | logging 支持级别、Logger 和处理器；breakpoint() 可进入调试器 |
| performance.now / DevTools Performance/Memory | perf_counter、cProfile、tracemalloc；原生扩展/GPU 还需匹配的工具 |

```javascript
const {performance} = require('node:perf_hooks')
const start = performance.now()
let total = 0
for (let i = 0; i < 10000; ++i) total += i
console.log(total, performance.now() - start >= 0)
```

```python
import time

start = time.perf_counter()
total = sum(range(10000))
print(total, time.perf_counter() - start >= 0)
```

两者输出 49995000 和真值。JS performance.now() 为毫秒，Python perf_counter() 为秒。测量具体耗时要保持相同逻辑、工作量、环境，并重复采样。

## 二、运行环境与依赖

先看 [项目 README](../../README.md)、[Studio README](../../services/studio/README.md)、[测试文档](../testing.md)。项目运行通常使用 Python 3.12、对应依赖和模型/Docker；本机 3.13 可用于纯 Python 学习示例。

仓库根目录 WSL/Bash，下列步骤选择适合已有环境的一条路径：

```bash
# 已存在且兼容的环境
source .venv/bin/activate
python --version
python -m pip --version
python -m pip check
```

若没有兼容环境，根据项目示例和所用的 Python 版本准备单独学习环境；以下为手动示例。

```bash
python3.12 -m venv .venv-learning
source .venv-learning/bin/activate
python -m pip install -r services/studio/requirements/base.txt
```

项目渲染/SIP 有额外依赖，应根据目标选择。Windows 激活脚本位于 Scripts，解释器和系统二进制依赖可能不同。用 python -m pip 可确认 pip 随当前解释器运行。

requirements 文件可包含版本范围、固定版本及来源；它不总是完整锁文件。pyproject.toml 可同时配置构建元数据和工具。独立项目示意（本项目已有自己的 requirements/部署配置，练习无需改仓库配置）：

```toml
[project]
name = "studio-learning-example"
version = "0.1.0"
requires-python = ">=3.12"

[tool.pytest.ini_options]
testpaths = ["tests"]
```

如果作为可安装包分发，还要按实际构建方式配置 build-system 和包布局。环境变量通常以字符串输入，避免打印真实 API Key、认证头等敏感配置。

## 三、测试与 demo

先运行最小相关测试，在仓库根目录使用项目环境：

```bash
PYTHONPATH=services:tests/unit python -m unittest test_model_clients
PYTHONPATH=services:tests/unit python -m unittest test_rtp_delta
```

项目文档的完整单元与协议回归入口：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=services:tests/unit python -m unittest discover -s tests/unit
```

Studio 的 Python 入口可从 services 目录运行 python -m studio，运行前需要所需服务和环境设置。部署 demo 应根据当前 README 的 Intel GPU/WSL 或 Windows 等适用入口操作。若已有运行的 demo，可以查看 /healthz、页面或对应冒烟脚本；如果模型和硬件不齐，使用 TestServer 和 fake 验证局部功能。

实际项目的 WSL Docker demo 日志入口示意（需要相关服务已经按 README 启动）：

```bash
bash bin/demo ps
bash bin/demo logs --tail 50 studio wav2lip
```

操作前记录基线配置与启动条件。从一个可重复现象出发，只调整一个参数，并使用同一输入对比；修改学习环境中的配置，保留原值以便恢复。

## 四、日志与 Trace

```python
import logging
import time

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("lesson21")

started = time.perf_counter()
values = sum(range(1000))
log.info("processed total=%d elapsed_ms=%.2f", values, (time.perf_counter() - started) * 1000)
```

输出包含 INFO lesson21 processed total=499500 elapsed_ms=...。logging 可控制输出级别，logger 名称定位模块。异常处理路径中 LOG.exception 记录异常与堆栈；trace 更适合追踪一轮中各阶段相对时间。

打开 [trace.py](../../services/studio/diagnostics/trace.py)：
- Trace.__init__ 记录 started = perf_counter、UTC 时间、events。
- mark(stage, **fields) 保存相对毫秒数和阶段名称。
- snapshot 根据阶段 start/end 计算 elapsed，处理 failure 状态和首帧延迟，并在具备统计时调用 rtp_delta。
- save 将 snapshot 序列化，再 to_thread 调用 write_atomic。临时文件写完后替换目标，避免读取半份 JSON。

[docs/trace-schema.md](../trace-schema.md) 描述诊断载荷；API 在 /api/sessions/{session}/trace 读取会话实时诊断。可利用现有 demo 观察 input.end、llm.first_token、tts.first_bytes、media.audio_first_frame 等事件。流式阶段可能重叠，不能把各阶段耗时简单相加推断端到端延迟。

```python
events = {"input.end": 100, "asr.end": 180,
          "llm.first_token": 250, "tts.first_bytes": 400, "media.audio_first_frame": 560}
print("after input → audio", events["media.audio_first_frame"] - events["input.end"])
print("ASR tail", events["asr.end"] - events["input.end"])
```

结果为 460ms、80ms。若事件缺失，先确定该阶段是否启动、是否失败，或当前模式根本不经过该阶段；不要用不存在的标记硬算。

## 五、断点与调用栈

在独立练习里运行 python -m pdb your_script.py，或在函数中加入 breakpoint()，使用 IDE 时可直接在源码点击断点。常用 pdb 命令：n（下一行）、s（进入）、c（继续）、p 表达式、where（调用栈）、q（退出）。练习从第 14 课的 Manager.close 或第 17 课解析函数进入，观察调用参数和共享对象。异步服务停在调试器可能暂停整个事件循环，应使用可控学习环境及单元测试。

## 六、CPU 与内存性能分析

cProfile 提供函数调用次数和耗时统计；tracemalloc 记录由 Python 跟踪的内存分配，可比较快照。NumPy 原生缓冲、GPU 显存、RSS 等不一定全部反映在 tracemalloc 中。

```python
import cProfile
import io
import pstats
import tracemalloc

def work():
    return [str(i) for i in range(3000)]

profile = cProfile.Profile()
profile.enable()
data = work()
profile.disable()
output = io.StringIO()
pstats.Stats(profile, stream=output).sort_stats("cumulative").print_stats(5)
print(output.getvalue())

tracemalloc.start()
before = tracemalloc.take_snapshot()
retained = work()
after = tracemalloc.take_snapshot()
print("largest allocation", after.compare_to(before, "lineno")[0].size_diff, "bytes")
del retained
tracemalloc.stop()
```

预期看到函数调用统计以及分配差值，数值依版本和系统变化。cumulative 包含子调用耗时，tottime 不包含子调用。对 Python 分配使用 tracemalloc，若 trace 增长、缓存容量或帧原生内存异常，再选择匹配的观察工具。结合第 13 课的对象所有权和引用生命周期理解结果。

## 七、动手与验收

1. 重复运行一个项目测试，记录解释器与依赖环境、命令和结果。
2. 在可用 demo 或 fake 中改变一个配置，保留输入及原值，比较延迟或状态。
3. 使用 pdb/IDE 观察一次函数参数与调用栈，输出一组结构化日志。
4. 用 cProfile 和 tracemalloc 测量独立可重现操作，说明哪些指标可以解释发现、哪些不能。

- [ ] 能独立识别 Python 环境、pip/venv 和依赖文件的作用及与 npm 的差异。
- [ ] 能运行相关测试，定位 trace 的一轮耗时并将日志关联到模块。
- [ ] 能使用断点、函数 CPU 统计与 Python 分配快照，并解释测量限制。
- [ ] 有一份可复现的故障排查记录，包含输入、现象、测量、结论和验证。

下一课：独立完成一次真实改造。
