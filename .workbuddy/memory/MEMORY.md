# 项目长期记忆 · AvaStack

## 学习者背景与教学偏好

- 用户原本做**前端开发**，熟悉 JavaScript。**Python 零基础起步**，但不要按纯零基础讲。
- 讲解 Python 概念时**优先用 JavaScript 对照**：每个新概念尽量给出 JS 中的对应写法/类比，帮助迁移已有知识。
- **必须写清楚 Python 与 JS 的不一致/易错点**（用户明确要求，2026-12-19）：对照讲解不能只说"像 JS"，必须明确指出两者**哪里不一样、哪里会踩坑**。每课在穿插对照时突出差异，并在讲义末尾集中列一张"PY vs JS 差异/易错点"表。典型差异：协程惰性（Python 调用不执行 vs JS 调用即执行）、TaskGroup 失败即取消与 Promise.all 不取消、布尔 `True/False` 大写、None vs null、self 显式 vs this 隐式、缩进 vs 花括号、类型注解不强制等。
- 尤其有效的对照点：
  - 变量/常量：`let`/`const` ↔ Python 变量/全大写常量约定
  - 容器：JS 数组 ↔ list，`Map`/对象 ↔ dict，Set ↔ set
  - 函数：JS 函数/箭头函数 ↔ `def`，默认参数、展开运算符 ↔ `*args/**kwargs`
  - 类：`class`/`constructor`/`this` ↔ `class`/`__init__`/`self`
  - 装饰器 ↔ 高阶函数/HOC，`@dataclass` ↔ TS interface/类型注解
  - async/await、事件循环、Promise ↔ Python asyncio 协程/事件循环/Task（**几乎一一对应，是最大优势**）
  - `Promise.all` ↔ `asyncio.gather`/`TaskGroup`
- 对照文档：`docs/course/js-python-cheatsheet.md`（随课程维护，逐课补充）。
- 课程进度与讲解形式见 `docs/course/README.md` 与 `COURSE-PLAN.md`。

## 课程项目约定

- 学习资料统一放 `docs/course/`，随 Git 提交；每上完一课更新 README.md 与 COURSE-PLAN.md 两处进度并提交。
- 提交信息格式：`docs(course): 完成第 N 课并更新进度`。
- 讲义命名 `lesson-XX.md`（两位课次编号）。
