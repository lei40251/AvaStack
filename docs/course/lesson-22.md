# 第 22 课｜独立完成一次真实改造

> 目标：综合前 21 课，独立从真实需求出发，完成代码设计、实现、测试和回归检查。本课提供任务选择、实施指导和验收标准，具体改动在学习时由学员完成。

## 一、与 JS/TS 的关键差异（综合回顾）

| 在 JS/TS 中熟悉的思路 | 在 Python 项目中的检查 |
| --- | --- |
| async 函数调用通常立即启动 | 有没有忘记 await 或调度协程？任务由谁管理？ |
| Promise.all 不会自动取消其他操作 | 是否需要 TaskGroup、shield、取消后的资源清理？ |
| TS 类型与接口 | 运行时输入是否验证，Protocol 是否满足契约？ |
| const、对象展开 | 是否误用共享可变默认值、浅拷贝、类属性？ |
| ArrayBuffer / TypedArray | PCM dtype、字节序、长度及视图生命周期是否正确？ |
| Jest、前端日志及工具 | unittest/pytest、logging、trace、性能分析是否证明改动？ |

先预测下列两段队列式缓存示例的写法。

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

## 二、选择一个真实需求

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

下面是独立的纯函数练习，正式改动时应复用真实 Trace 的已有逻辑。

```python
def elapsed_ms(marks, start, end):
    if start in marks and end in marks:
        return round(marks[end] - marks[start], 2)
    return None

assert elapsed_ms({"start": 100.25, "end": 125.5}, "start", "end") == 25.25
assert elapsed_ms({"start": 0, "end": 10}, "start", "end") == 10
assert elapsed_ms({"start": 0}, "start", "end") is None
print("3 checks passed")
```

输出 3 checks passed。标记值为 0 时不能依赖真值判断，必须检查键是否存在。JS 中使用 truthiness 也会丢弃 0；在 Python 中 dict 索引缺键会抛 KeyError，因此应定义缺失行为并验证。真正实现应考虑当前 Trace.snapshot 的 elapsed 字典惯例、重复标记采用的时刻以及新增输出是否适合缺失时省略。

## 三、完整实现流程

### 1. 需求与当前行为

用三句话描述现状、目标、验收条件。记录可重现输入、现有接口调用和实际输出。若仓库已有工作区改动，先用 git status --short 识别并尊重这些改动，避免覆盖。

### 2. 调用链与设计

列出入口、负责模块、相关对象、资源所有者和结果。示例方向：Trace.mark → events → Trace.snapshot → DiagnosticsAPI.trace → 浏览器；先查找真实调用和测试再决定实现。修改字段时确认序列化类型、缺失及边界行为；修改异步路径时要追踪取消、超时和并发清理。

### 3. 实现与测试

基于现有代码风格完成尽可能小的改动。测试覆盖要求的正常路径及实际风险对应的边界或失败路径。按第 14、21 课方式运行目标测试，例如：

```bash
git status --short
git diff --check
PYTHONPATH=services:tests/unit python -m unittest test_rtp_delta
```

示例测试针对诊断/统计相关方向；实际应选择直接覆盖本次变更的测试，必要时为缺失行为补充断言。模型不可用时可用 fake 或本地 TestServer，但必须说明哪些实际交互未验证。

### 4. 回归与说明

通过 git diff 逐行确认改动意图，检查：
- 现有调用方处理新行为是否合理，配置与响应兼容性如何。
- 异常、任务取消、数据有效性、容量和资源释放是否正确（针对本次改动的风险）。
- 日志或 Trace 是否与预期对应，是否有可重复验证的结果。

整理交付说明，包括需求、实例输入输出、调用链、改动文件、测试命令及结果、未验证项。实际提交遵循你的仓库流程。

## 四、结业练习记录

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

## 五、最终验收

- [ ] 能独立阅读相关真实源码，解释从入口到结果的调用链。
- [ ] 能写出满足需求的 Python 改动，说明语言机制、状态和资源影响。
- [ ] 能用针对性测试或可复现日志证明行为，处理必要的错误路径。
- [ ] 能自行检查 diff，解释改动对现有调用和功能的影响。
- [ ] 能指出尚未验证的实际环境或运行场景。
- [ ] 已独立完成一个真实改造并记录证据。

至此完成 AvaStack Studio 22 课。可依据实际验收情况再次回顾对应讲义、JS/Python 速查和源码，并应用于后续项目开发。
