# 第 22 课｜独立完成一次真实改造

> 目标：综合前 21 课，独立从真实需求出发，完成代码设计、实现、测试和回归检查。本课提供任务选择、实施指导和验收标准，具体改动在学习时由学员完成。

## 一、选择一个真实需求

选择一个范围明确、可用项目源码及本地测试验证的改动。

| 方向 | 起点 | 必须验证的行为 |
| --- | --- | --- |
| 新增一个小 API 或扩展已有诊断响应 | api/app.py、api/diagnostics.py | JSON 结构、错误码、兼容已有调用 |
| 增加一个配置项 | config.py、使用该字段的模块 | 默认值、输入边界、实际生效 |
| 增加 trace 指标 | diagnostics/trace.py、调用 mark 的模块 | 标记缺失、正常路径、时间单位、既有输出 |
| 改善会话行为 | session/session_manager.py、session.py | 正常关闭、异常/取消、共享资源、容量及已有行为 |

先确认需求尚未被现有实现满足再设计。如果功能已存在，可将其作为源码说明与回归研究，选择另一个实际小功能完成结业改造。

### 示例选题：诊断接口新增一个可测试的派生耗时

阅读 Trace.snapshot()，从已有的相对时间标记推导一个用户需要且当前尚未提供的延迟指标；例如候选 llm.start 至 llm.first_token 的耗时（正式实作前先检查当前 schema 及已有字段）。定义字段名、单位、当任一标记缺失时的行为、对现有 snapshot 的兼容性。不要未经检查改协议或改变其他指标含义。

直接以 Trace.snapshot() 的现有计算逻辑为改造起点。

**示例：从现有实际代码定位改造点**（[services/studio/diagnostics/trace.py](../../services/studio/diagnostics/trace.py#L33-L55)）

```python
def snapshot(self, *, live=False):
    """生成轮次状态和耗时，正文预览只出现在实时响应中。"""
    now = round((time.perf_counter() - self.started) * 1000, 2)
    by_stage = {event["stage"]: event for event in self.events}
    marks = {stage: event["ms"] for stage, event in by_stage.items()}
    elapsed = {stage: round(marks[stage + ".end"] - marks[stage + ".start"], 2)
               for stage in STAGES if stage + ".start" in marks and stage + ".end" in marks}
    for name, start, end in (
        ("after_input_to_asr", "input.end", "asr.end"),
        ("after_voice_to_audio", "input.last_voice", "media.audio_first_frame"),
        ("after_input_to_audio", "input.end", "media.audio_first_frame"),
        ("after_input_to_video", "input.end", "media.video_first_frame"),
    ):
        if start in marks and end in marks:
            elapsed[name] = round(marks[end] - marks[start], 2)
    post_capture = {stage: elapsed[stage] for stage in ("llm", "tts", "render") if stage in elapsed}
    if "after_input_to_asr" in elapsed:
        post_capture["asr_tail"] = elapsed["after_input_to_asr"]
    slowest = max(post_capture, key=post_capture.get) if post_capture else None
```

这就是前面示例选题涉及的计算位置。先找到 `marks`、`elapsed` 和已存在的跨阶段映射，依据当前需求确定起止 stage，在循环中添加映射；现有条件会自动处理缺失事件。例如 after_voice_to_audio 用于旧记录兼容，当前长连接没有 input.last_voice，因此新轮次通常只有 after_input_to_audio；提交时刻不是物理最后一句声音结束的时刻。随后追踪 snapshot 的调用方，确认新键是否需要前端展示。

可以试着在原始源码中选一个尚未计算的跨阶段耗时，先写含起止事件及缺少其中一个事件的验收用例，再着手改造。

先用项目的真实 Trace 实例验证已有指标的行为，再基于同一方式添加新指标的测试。在 Studio 项目环境（services 在 Python 模块搜索路径内）运行：

```python
from studio.diagnostics.trace import Trace

trace = Trace("lesson22", "demo")
trace.events = [
    {"stage": "input.end", "ms": 0},
    {"stage": "asr.end", "ms": 10},
]
elapsed = trace.snapshot()["duration_ms"]
assert elapsed["after_input_to_asr"] == 10
assert "after_input_to_audio" not in elapsed
```

起始标记为 0 时依旧可以计算，因为源码检查字典键是否存在。如果缺少首帧标记，派生指标不会出现在结果中。沿用这一约定，先编写新指标的验收断言，再修改实际映射。

## 二、完整实现流程

### 1. 需求与当前行为

用三句话描述现状、目标、验收条件。记录可重现输入、现有接口调用和实际输出。若仓库已有工作区改动，先用 git status --short 识别并尊重这些改动，避免覆盖。前端靠 TS 类型和接口在编译期约束数据形状，Python 是动态类型，运行时输入是否验证、Protocol 是否满足契约都要在需求阶段想清楚并写明。

### 2. 调用链与设计

列出入口、负责模块、相关对象、资源所有者和结果。示例方向：Trace.mark → events → Trace.snapshot → DiagnosticsAPI.trace → 浏览器；先查找真实调用和测试再决定实现。修改字段时确认序列化类型、缺失及边界行为。前端里 async 函数调用通常立即启动、Promise.all 也不会自动取消其他操作；设计 Python 异步路径时要检查有没有忘记 await 或调度协程、任务由谁管理，以及是否需要 TaskGroup、shield 和取消后的资源清理。

### 3. 实现与测试

基于现有代码风格完成尽可能小的改动。测试覆盖要求的正常路径及实际风险对应的边界或失败路径。按第 14、21 课方式运行目标测试，例如：

```bash
git status --short
git diff --check
PYTHONPATH=services:tests/unit python -m unittest test_rtp_delta
```

示例测试针对诊断/统计相关方向；实际应选择直接覆盖本次变更的测试，必要时为缺失行为补充断言。模型不可用时可用 fake 或本地 TestServer，但必须说明哪些实际交互未验证。

前端用 Jest 和浏览器日志工具验证行为，这个项目靠 unittest/pytest、logging、trace 和性能分析来证明改动。实现时还要留意 Python 特有的坑：前端用 const 和对象展开时不太会遇到共享可变默认值的问题，而 Python 的函数默认参数在定义时只求值一次，看这段队列式缓存的对比：

```javascript
function makeHistory(item, history = []) {
  history.push(item)
  return history
}
console.log(makeHistory('A').length, makeHistory('B').length)
```

```python
def make_history(item, history=[]):
    history.append(item)
    return history

print(len(make_history("A")), len(make_history("B")))
```

JS 输出 1 1；Python 输出 1 2。Python 默认参数在函数定义时求值一次；改成 history=None 并在函数内创建列表可以隔离会话。如果真实项目对象需要可变字段，也应使用 dataclass field(default_factory=list) 等符合所有权的方式。

### 4. 回归与说明

通过 git diff 逐行确认改动意图，检查：
- 现有调用方处理新行为是否合理，配置与响应兼容性如何。
- 异常、任务取消、数据有效性、容量和资源释放是否正确（针对本次改动的风险）。
- 日志或 Trace 是否与预期对应，是否有可重复验证的结果。

前端用 ArrayBuffer/TypedArray 时要留意字节序和视图，Python 处理 PCM 等二进制数据时同样要确认 dtype、字节序、长度以及视图生命周期是否正确，这些属于上面"数据有效性"检查的一部分。

整理交付说明，包括需求、实例输入输出、调用链、改动文件、测试命令及结果、未验证项。实际提交遵循你的仓库流程。

## 三、结业练习记录

完成下面的自评，验收时用实际证据回答：

| 项目 | 学员记录 |
| --- | --- |
| 需求和可复现的输入 | 待填写 |
| 涉及入口与模块、调用链 | 待填写 |
| JS/Python 关键差异（至少一项） | 待填写 |
| 实现及关键设计决策 | 待填写 |
| 正常、错误或边界测试 | 待填写 |
| 运行结果与待验证项 | 待填写 |
| git diff 自查结果 | 待填写 |

## 四、最终验收

- [ ] 能独立阅读相关真实源码，解释从入口到结果的调用链。
- [ ] 能写出满足需求的 Python 改动，说明语言机制、状态和资源影响。
- [ ] 能用针对性测试或可复现日志证明行为，处理必要的错误路径。
- [ ] 能自行检查 diff，解释改动对现有调用和功能的影响。
- [ ] 能指出尚未验证的实际环境或运行场景。
- [ ] 已独立完成一个真实改造并记录证据。

至此完成 AvaStack Studio 22 课。可依据实际验收情况再次回顾对应讲义、JS/Python 速查和源码，并应用于后续项目开发。
