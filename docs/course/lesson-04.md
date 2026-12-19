# 第 04 课｜列表、字典、元组、集合

> 本课目标：掌握 Python 四种容器，理解索引、键值对、遍历与推导式，并用 `build_tts_settings()` 理解为什么那里用字典。

---

## 一、回顾上一课

第 3 课学了基本类型（int/str/bool/Path）、类型注解、可变与不可变、`frozen=True`。这节课学**容器**——把多个值组织在一起的数据结构。

`config.py` 里大多是单个值（一个端口、一个地址），而 `app.py` 里要管理"多个 TTS 引擎的配置"，这就用到了容器。

---

## 二、四种容器一览

| 容器 | 写法 | 特点 | 可变 | JS 对照 |
| --- | --- | --- | --- | --- |
| 列表 list | `[1, 2, 3]` | 有顺序，可重复 | 可变 | `Array` |
| 元组 tuple | `(1, 2, 3)` | 有顺序，不可改 | 不可变 | 无原生（近似 `Object.freeze([])`） |
| 字典 dict | `{"a": 1, "b": 2}` | 键值对，按 key 取值 | 可变 | `Object` / `Map` |
| 集合 set | `{1, 2, 3}` | 无序，不重复 | 可变 | `Set` |

**对照 JS**：list、dict、set 分别可用 JS 的 Array、Object/Map、Set 作为迁移起点。只有 tuple（元组）JS 没有原生等价物，可以粗略理解成"冻结的数组"。基本操作易于迁移，但索引、真值、缺失键以及相等语义均有差异。

---

## 三、列表（list）

有序的一串值，用方括号：

```python
engines = ["melo", "moss", "kokoro"]
```

**索引**：从 0 开始取元素。

```python
>>> engines[0]
'melo'
>>> engines[-1]        # 负数从末尾数
'kokoro'
```

**增删改**：列表可变。

```python
>>> engines.append("new")   # 追加
>>> engines[0] = "Melo"     # 修改
>>> len(engines)            # 长度
4
```

**切片、删除与修改**：`list[start:stop:step]` 使用左闭右开的区间。普通列表切片创建浅副本。`remove(value)` 删除首个匹配值，`pop(index)` 删除并返回索引元素，`del items[i]` 删除该元素。JS 的 slice/splice 语义要分别比较；Python 的 list.pop 默认删除最后一项。

```python
items = [1, 2, 3, 4]
print(items[1:3], items[::-1])
print(items.pop(), items)
items.remove(2)
print(items)
```

输出 [2, 3] [4, 3, 2, 1]、4 [1, 2, 3]、[1, 3]。切片越界通常会自动截断，单个索引越界会抛 IndexError。

**遍历**：用 for 循环逐个取。

```python
>>> for e in engines:
...     print(e)
Melo
moss
kokoro
new
```

---

## 四、字典（dict）—— 本课重点

字典存**键值对（key: value）**，用花括号，按 key 取值：

```python
>>> tts = {"melo": 22050, "moss": 22050}
>>> tts["melo"]
22050
```

**为什么用字典**：当你需要"根据一个名字找到对应的东西"时。列表靠位置（第 0 个、第 1 个），字典靠名字（"melo" 的配置、"moss" 的配置）。

**对照 JS**：dict 可用于类似 JS 对象的键值查找场景——`tts = {"melo": 22050}` 等价于 `const tts = {melo: 22050}`，`tts["melo"]` 等价于 `tts["melo"]`（或 `tts.melo`）。你在前端用对象做查找表、按 key 取值的经验可以迁移，但必须区分缺失键、键类型和相等语义。

**增删改**：

```python
>>> tts["kokoro"] = 22050   # 新增/修改
>>> "melo" in tts           # 判断 key 是否存在
True
```

字典按照插入顺序迭代；`del tts["melo"]` 删除键，`pop(key, default)` 还可以取出并删除值。字典键必须可哈希，而值可以是容器等任意对象。`dict.get()` 在缺失时返回默认值。下面仍使用原来的 tts 继续遍历。

**遍历**：

```python
>>> for name, rate in tts.items():
...     print(name, rate)
melo 22050
moss 22050
kokoro 22050
```

---

## 五、用 `build_tts_settings()` 理解字典的选择

看 `app.py` 第 22–28 行的真实函数：

```python
def build_tts_settings(settings):
    tts_settings = {"melo": settings}
    if settings.tts_moss_url:
        tts_settings["moss"] = replace(settings, tts_url=settings.tts_moss_url, tts_sample_rate=22050, tts_speaker="ZH")
    if settings.tts_kokoro_url:
        tts_settings["kokoro"] = replace(settings, tts_url=settings.tts_kokoro_url, tts_sample_rate=22050, tts_speaker="ZH", tts_max_audio_seconds=60)
    return tts_settings
```

逐行拆解：

1. `tts_settings = {"melo": settings}`：创建一个字典，默认放入 `melo` 引擎，它的配置就是原始 `settings`。
2. `if settings.tts_moss_url:`：如果配置了 MOSS 的地址，就往字典里加一个 `"moss"` 键，值是派生出来的配置（`replace(...)` 第 8 课讲，先理解为"复制一份并改几个字段"）。
3. 同理处理 Kokoro。
4. `return tts_settings`：返回这个字典。

**为什么这里用字典而不是列表？**

因为后面要"按引擎名字取配置"——比如页面选择了 MOSS，代码就要 `self.tts_providers["moss"]` 拿到对应客户端。字典的 key（引擎名）正好是查找的钥匙。如果用列表，就得记住"moss 是第几个"，既脆弱又难读。

这个字典的结构是：

```
{
  "melo":   <Settings 配置>,
  "moss":   <Settings 配置>,   # 仅当配置了 URL
  "kokoro": <Settings 配置>    # 仅当配置了 URL
}
```

**验收点**：能说出为什么"引擎名 → 配置"适合用字典。

---

## 六、元组（tuple）

有序但**不可改**，用圆括号：

```python
>>> point = (1, 2)
>>> point[0]
1
>>> point[0] = 9      # 报错，元组不可改
```

元组适合放"一组不该被改动的相关值"。一个常见细节：单元素元组要加逗号 `(1,)`，否则 `(1)` 只是数字 1。

---

## 七、集合（set）

集合没有保证的插入或排序迭代顺序、元素不重复；元素必须可哈希。非空集合可以用花括号，空集合必须用 set()，因为 {} 是空字典。

```python
>>> tags = {"asr", "llm", "tts"}
>>> "asr" in tags       # 快速判断存在
True
>>> tags.add("render")  # 添加
```

集合的两大用途：去重和快速成员判断。`list(set(items))` 不保证保留输入顺序，若要按首次出现顺序去重，可对可哈希元素使用 `list(dict.fromkeys(items))`。集合还支持并集 `a | b`、交集 `a & b`、差集 `a - b`、子集 `a <= b`；Studio 的 Origin 校验和媒体首帧检查使用了这类写法。

```python
a = {"asr", "tts"}
b = {"tts", "llm"}
print(sorted(a | b), sorted(a & b), sorted(a - b), {"tts"} <= a)
```

输出 ['asr', 'llm', 'tts'] ['tts'] ['asr'] True。使用 sorted 仅为了让示例输出稳定。

代码里的实际例子在 `conversation.py` 第 56 行：

```python
sent = {event["stage"] for event in trace.events}
```

这是**集合推导式**，收集所有事件的 stage 名（自动去重），后面用它判断必需阶段是否都出现了。

---

## 八、推导式（comprehension）

推导式是 Python 简洁的容器构造语法，非常重要。

**列表推导式**：

```python
>>> [x * 2 for x in [1, 2, 3]]
[2, 4, 6]
```

**集合推导式**（上面代码里的）：

```python
>>> {x * 2 for x in [1, 2, 3]}
{2, 4, 6}
```

**字典推导式**：

```python
>>> {x: x * 2 for x in [1, 2, 3]}
{1: 2, 2: 4, 3: 6}
```

**对照 JS**：推导式相当于数组方法链——`[x*2 for x in arr]` ≈ `arr.map(x => x*2)`；`{x*2 for x in arr}` ≈ `new Set(arr.map(x => x*2))`；`{x: x*2 for x in arr}` ≈ `Object.fromEntries(arr.map(x => [x, x*2]))`。这些例子表达类似的转换；Python 推导式与 JS 回调方法在作用域、对象键及迭代行为上仍有差异。你熟悉的 `.map()`/`.filter()` 思维可以直接套过来。

推导式可变换并过滤元素，收集成新容器。例如 `[x * 2 for x in range(5) if x % 2 == 0]` 结果为 [0, 4, 8]，相当于先筛选后映射。圆括号包围的生成器表达式在第 11 课学习。它是 Python 的标志性写法，读项目代码时到处可见。

---

## 九、本课动手任务

在 Python 交互环境里输入：

```python
>>> engines = ["melo", "moss", "kokoro"]
>>> engines[0]
>>> engines.append("new")
>>> tts = {"melo": 22050, "moss": 22050}
>>> tts["melo"]
>>> tts["kokoro"] = 22050
>>> for name, rate in tts.items():
...     print(name, rate)
>>> [x * 2 for x in [1, 2, 3]]
>>> {x * 2 for x in [1, 2, 3]}
```

再打开 `app.py` 第 22–28 行，对照讲解读一遍 `build_tts_settings()`，确认能说清每一行在做什么。最后仿照下列函数返回一个引擎名称到采样率的字典（函数定义细节见第 5 课），尝试新增、删除并读取一项。

```python
def engine_rates():
    rates = {"melo": 22050, "moss": 22050}
    rates["kokoro"] = 22050
    return rates

print(engine_rates())
```

---


## 与 JS/TS 的关键差异

| 主题 | JS/TS | Python |
| --- | --- | --- |
| 访问越界 | arr[99] 通常返回 undefined；arr[-1] 是属性访问 | list[99] 抛 IndexError；list[-1] 返回最后一个元素 |
| 缺失键 | 普通对象读取缺失属性通常得到 undefined | dict[key] 抛 KeyError；dict.get(key, default) 可指定默认值 |
| key 类型 | 普通对象属性键为字符串或 Symbol；Map 可用对象作为键 | dict key 必须可哈希；可用数字、字符串、可哈希元组等 |
| 容器遍历 | for...of 遍历数组值；Object.keys/entries 读取对象键值 | for k in dict 默认遍历 key；items() 得到键与值 |
| 相等与排序 | 数组用 === 比较引用；sort() 默认按字符串排序 | list 用 == 比较元素值；sorted() 默认按元素的比较规则排序 |
| 浅拷贝 | 展开数组或对象复制外层 | list/dict.copy()、切片等也仅复制外层；tuple 仅保证自身元素引用不可替换 |

**行为对照**：

```javascript
const items = [10, 2, 1]
console.log(items[-1], items[99])
console.log(items.sort().join(','))
console.log({}.missing)
```

```python
items = [10, 2, 1]
print(items[-1])
try:
    print(items[99])
except IndexError:
    print("IndexError")
print(sorted(items))
print({}.get("missing"))
```

JS 输出 undefined undefined、1,10,2、undefined；Python 输出 1、IndexError、[1, 2, 10]、None。

**Studio 易错点**：TTS 引擎配置表使用 dict。直接访问不存在的引擎会抛 KeyError；对可选键应选择明确的默认值或按项目约定处理错误。切勿以为 list、dict 或 tuple 中的嵌套对象会因外层复制或不可变而自动隔离。

**回顾练习**：写出 Python 的 dict 遍历代码，对比 JS 的 Object.entries；解释为什么对空容器使用 `if container` 与 JS 的真值判断结果不同。

---

## 十、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能说出四种容器的特点和适用场景；
- [ ] 能解释"引擎名 → 配置"为什么适合用字典；
- [ ] 能读懂 `build_tts_settings()` 的每一行；
- [ ] 能看懂列表/集合/字典推导式；
- [ ] 完成动手任务。

---

## 十一、下一课预告

**第 05 课｜函数与参数**：掌握函数定义、参数、返回值、作用域，动手改造 `build_tts_settings()` 增加一个引擎分支。
