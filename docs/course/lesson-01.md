# 第 01 课｜项目全景与学习地图

> 本课目标：不写复杂代码，先搞清楚**这个项目在做什么、一轮语音对话经历哪些环节、Python 和 Studio 分别是什么角色**，并确认你的学习环境可用。

---

## 一、先建立一个直觉：这个项目是做什么的

想象一个数字人客服：你在网页上说话，屏幕里的虚拟人用口型跟着动，还能听懂你的话、用语音回答你。

AvaStack 就是搭这套系统的工程。它的核心服务端叫 **Studio**，职责是"总调度"：

- 接收浏览器传来的声音；
- 把声音交给识别服务转成文字；
- 把文字交给大模型生成回复；
- 把回复交给语音合成服务变成声音；
- 把声音和口型画面送回浏览器播放。

项目里除了 Studio，还有 FunASR（语音识别）、Qwen（大模型）、三种 TTS（语音合成）、Wav2Lip Renderer（口型渲染）等独立服务。Studio 是把它们串起来的那个"大脑"。

> 对应文档：`README.md`、`docs/architecture.md`。

---

## 二、一轮对话的 5 个环节（本课最重要的图）

请记住这条链路，后续 21 课以这条主要业务链路为实践背景：

```
① 采集      浏览器麦克风 → WebRTC → Studio 接收音频并重采样为 16kHz PCM
② 识别      Studio → FunASR 长连接：持续识别，按语音分段提交最终文本
③ 生成      Studio → LLM(Qwen)：文字转成回复文本
④ 合成/渲染 Studio → TTS：文本转成语音；Studio → Renderer：语音配口型画面
⑤ 回传      Studio 把音频+画面通过 WebRTC 送回浏览器播放
```

一次连接可以包含多轮对话。Studio 为整个会话保持音频输入和 FunASR 长连接，每次自动分段提交一轮结果。后续第 10、16 课会讲解会话队列和单轮 Future 的关系。

**原声直驱**是另一条更短的分支：跳过了②③及语音合成，你的声音直接送到渲染器配口型，所以画面跟着你的原声动。

**验收点**：学完这节课，你应该能不看书说出这 5 个环节。

---

## 三、Python 是什么，为什么这个项目用它

Python 是一门通用编程语言，语法接近自然语言，是 AI、数据处理、服务端领域的主力语言。这个项目选择它，有三个现实原因：

1. **AI 生态**：语音识别、大模型、TTS 这些能力的 Python 接口最成熟；
2. **异步并发**：一个 Studio 进程要同时处理多路对话，Python 的 `asyncio` 能很好地支撑；
3. **开发效率**：用较少代码表达复杂逻辑，适合快速迭代这种服务。

一句话：**你的学习目标是"用 Python 读懂并改造这个服务"**，所以我们不会孤立地学语法，而是每学一个知识点，就去看 Studio 里对应的真实代码。

---

## 四、确认你的学习环境

打开终端（Windows 上用 PowerShell 或 Git Bash），输入：

```bash
python --version
```

本机已确认可用，输出应为 `Python 3.13.14`（或相近版本）。

> 说明：项目**正式运行**需要 Python 3.12 加 Docker 和模型文件，第 14 课起按需准备单元测试环境，第 21–22 课再结合可用 demo 或模型服务实战。基础阶段可先用本机 Python 练习。

再准备一个编辑器（推荐 VS Code），用来打开项目里的源码文件。项目路径是：

```
<你的工作区>/services/studio/
```

---

## 五、读懂第一个文件：`__main__.py`

这是 Studio 的启动入口，只有 6 行：

```python
"""通过 python -m studio 启动服务。"""

from .api.app import main

if __name__ == "__main__":
    main()
```

逐行解释：

| 代码 | 含义 |
| --- | --- |
| `"""..."""` | 模块文档字符串，说明用途并作为模块的 __doc__ 属性提供 |
| `from .api.app import main` | 从当前包的 `api/app.py` 里导入一个叫 `main` 的函数 |
| `if __name__ == "__main__":` | 判断"这个文件是不是被直接运行的" |
| `main()` | 调用主函数，启动整个服务 |

**对照 JS**：你熟悉的 Node.js 里，判断是否为主入口写 `if (require.main === module) { main() }`；Python 的 `if __name__ == "__main__": main()` 是同一件事——保护块内的 main() 只在模块作为主程序运行时调用；导入时仍会执行模块顶层的导入等代码。运行方式 `python -m studio` 也类似 `node index.js` / `npm start`。至于 `from .api.app import main`，就是 JS 的 `import { main } from './api/app.js'`，其中 Python 前导点依赖当前包上下文（第 2 课）。

**这里藏着两个 Python 基础概念**，本课先建立印象，后面课程会展开：

- **模块与导入**：`from ... import ...` 是 Python 复用代码的方式（第 02 课展开）；
- **主入口判断**：`if __name__ == "__main__"` 是 Python 程序的常见写法（第 02 课展开）。

**示例：启动入口如何把配置交给 HTTP 服务**（[services/studio/api/app.py](../../services/studio/api/app.py#L171-L174)）

```python
def main():
    logging.basicConfig(level=logging.INFO)
    config = Settings.load()
    web.run_app(create_app(config), host=config.bind_host, port=config.port)
```

`__main__.py` 调用的就是这里的 `main()`。先设置日志级别，再由 `Settings.load()` 读取运行配置，`create_app(config)` 构造整个 Studio 应用，最后交由 aiohttp 监听配置中的地址和端口。浏览器能访问 Studio 的前提就是这一步成功。

顺着往下读之前，可以先想一个问题：如果想知道监听端口从哪里来，应进入哪一个函数继续读？

## 六、本课动手任务

1. 在终端运行 `python --version`，确认输出版本号。
2. 用编辑器打开 `services/studio/__main__.py`，对照上面的表格读一遍。
3. 打开 `docs/architecture.md` 和 `services/studio/README.md`，浏览一眼，知道"详细文档在哪里"。

---

**读这份代码时的一个提醒**：Studio 的入口使用相对导入，直接执行包内 `__main__.py` 可能失去包上下文。应从正确的包搜索路径用 `python -m studio` 或项目提供的启动命令；不要把启动代码无条件放在可被测试导入的模块顶层。

## 七、本课验收标准

- [ ] （差异回顾，可结合后续练习补做）能独立解释本课至少两项 JS/Python 关键差异，并预测或验证对比例题的结果。
- [ ] 能口述一轮语音对话的 5 个环节（采集 → 识别 → 生成 → 合成/渲染 → 回传）；
- [ ] 能说清 Studio 是"总调度"角色，其他服务各司其职；
- [ ] 能运行 `python --version` 并看到版本号；
- [ ] 能读懂 `__main__.py` 这 6 行在做什么。

---

## 八、下一课预告

**第 02 课｜读懂第一个文件**：深入学习变量、常量、`import` 与模块，打开 `config.py`，把里面的配置字段做成一张"中文注释对照表"。
