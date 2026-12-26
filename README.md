# AvaStack Studio

Studio 通过 WebRTC 接收浏览器音频，回传声音和数字人画面，也支持 SIP 电话接入。

- **原声直驱**将你的声音和 Wav2Lip 生成的口型画面一起回传。
- **语音对话**使用 FunASR 识别语音，由兼容 OpenAI 接口的模型生成回复，再通过 TTS 播报。播报时可以插话。

[快速启动](#快速启动) · [常用命令](#常用命令) · [项目结构](#项目结构) · [文档与课程](#文档与课程)

## 快速启动

本机 Demo 面向 Windows、Ubuntu WSL2 和 Intel GPU。首次运行请先按[准备指南](docs/deployment.md#首次准备统一-demo)配置 Docker Desktop、模型、镜像和 `.env`。

准备完成后，双击 [start-docker-demo.cmd](bin/windows-docker/start-docker-demo.cmd)，或在 WSL 项目根目录运行以下命令。

```bash
bash bin/demo up -d --no-build --pull never --wait studio
```

打开 [本机 Demo](http://127.0.0.1:29500/)，选择模式并点击「输入示例录音」。使用麦克风时建议戴耳机，切换模式前先断开。

结束通话后，双击 [stop-docker-demo.cmd](bin/windows-docker/stop-docker-demo.cmd) 移除项目容器和网络并保留数据卷。要保留容器，可在 WSL 执行 `bash bin/demo stop`。

## 常用命令

以下 Bash 命令均在仓库根目录执行。按需要选择一条，首次构建前先核对 [.env.example](.env.example) 和[模型与镜像要求](docs/deployment.md#离线交付准备)。

### 本机 Demo

`bin/demo` 使用 Compose 项目 `xavatar-unified`，默认入口为 [29500](http://127.0.0.1:29500/)。启动 Studio 会一并启动模型服务、Wav2Lip 和 TURN。

| 操作 | 命令 |
| --- | --- |
| 初始化配置，保留已有文件 | `if [ ! -f .env ]; then cp .env.example .env; fi` |
| 检查 Compose 配置能否解析 | `bash bin/demo config -q` |
| 下载并校验头像检测权重 | `bash bin/demo prepare-avatar` |
| 从本地导入检测权重 | `bash bin/demo prepare-avatar /path/to/s3fd-619a316812.pth` |
| 构建 Studio 和渲染器 | `bash bin/demo build studio wav2lip` |
| 启动或应用配置变更 | `bash bin/demo up -d --no-build --pull never --wait studio` |
| 查看容器与健康状态 | `bash bin/demo ps -a` |
| 跟踪 Studio 和渲染日志 | `bash bin/demo logs --tail 100 -f studio wav2lip` |
| 仅重启 Studio，会中断通话 | `bash bin/demo restart studio` |
| 暂停整套服务，保留容器 | `bash bin/demo stop` |
| 移除容器和项目网络，保留命名卷 | `bash bin/demo down` |
| 切换到[双 GPU 低延迟渲染](docs/deployment.md#可选低延迟渲染intel-gpu--nvidia-gpu) | `bash bin/demo-lowlatency up -d --no-build` |
| 恢复默认渲染，移除多余容器 | `bash bin/demo up -d --no-build --remove-orphans` |

修改 `.env` 后重新执行启动命令。修改镜像内的源码后，先构建对应服务再启动。排障时先导出所需日志，移除容器会清除容器内的日志。

### Linux 正式部署

默认入口为 [29400](http://127.0.0.1:29400/healthz)。[部署指南](docs/deployment.md#正式部署)说明了密钥、网络、模型和存储要求。

| 操作 | 命令 |
| --- | --- |
| 检查配置、模型、密钥和本地镜像 | `bash bin/studio check` |
| 检查通过后启动 | `bash bin/studio start` |
| 为批量渲染器指定 NVIDIA GPU | `bash bin/studio --gpu start` |
| 查看状态 | `bash bin/studio status` |
| 跟踪 Studio 日志 | `bash bin/studio logs -f studio` |
| 停止服务并保留容器 | `bash bin/studio stop` |
| 构建项目指定版本的 FunASR | `bash bin/studio build-funasr` |
| 使用本机 CPU Qwen 启动 | `bash bin/studio local-llm up -d --no-build --pull never` |
| 停止本地 Qwen 版部署 | `bash bin/studio local-llm stop` |

### 测试与排障

在已安装 Studio 依赖的 Python 环境中运行。直驱冒烟测试需要先启动 Demo。

```bash
# 单元测试
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=services:tests/unit python -m unittest discover -s tests/unit

# 本机 Demo 健康检查与直驱冒烟测试
curl -fsS http://127.0.0.1:29500/healthz
PYTHONPATH=services python tests/integration/smoke_direct.py http://127.0.0.1:29500
```

- 服务启动失败时，先用 `bash bin/demo ps -a` 查看退出状态，再按服务名查日志。`demo-init` 正常初始化后应以状态码 0 退出。
- 容器健康检查不包含外部 SBC 注册。电话接入请另查 [SIP 注册与通话日志](docs/sip.md#实时查看注册和通话日志)。
- 音画异常时，断开会话后在页面下载[诊断包](docs/deployment.md#弱网与诊断)。开启明文抓包前请注意媒体和协商信息的保密要求。

## 项目结构

### 根目录

| 路径 | 用途 |
| --- | --- |
| [bin/](bin/) | Bash 入口和 Windows 一键启停脚本 |
| [deploy/](deploy/) | 配置检查、模型准备、Demo 初始化、反向代理及 TURN 配置 |
| [services/](services/) | Studio、渲染器和各模型服务的源码与镜像构建文件 |
| [tests/](tests/) | `unit/` 单元测试、`integration/` 联调脚本、`browser/` 浏览器测试、`fixtures/` 固定样本 |
| [docs/](docs/README.md) | 使用说明、接口参考、课程和实验报告 |
| `models/` | 本机模型权重、词表、渲染模型及默认头像等资源 |
| `state/` | 本地运行数据。正式部署将 `state/studio/` 挂载到 `/data`，统一 Demo 使用命名卷 |
| `delivery/` | 本地准备的离线交付材料 |
| `.local/`、`.venv/`、`.vscode/` | 本地准备文件、Python 虚拟环境和编辑器配置，按环境生成 |
| [compose.yaml](compose.yaml) | 基础部署和本地 LLM 配置 |
| [compose.demo.yaml](compose.demo.yaml) | 统一 Demo 服务及可选的双 GPU 渲染配置 |
| [.env.example](.env.example)、`.env` | 配置模板和本机实际配置。凭据保留在本机 |
| [.gitignore](.gitignore)、[.gitattributes](.gitattributes) | Git 忽略规则和文件属性 |

### 启动与部署脚本

| 文件 | 用途 |
| --- | --- |
| [bin/demo](bin/demo)、[bin/demo-lowlatency](bin/demo-lowlatency) | 加载统一 Demo 配置，后者额外启用双 GPU 渲染 |
| [bin/studio](bin/studio) | 检查、启动和管理 Linux 正式部署 |
| [bin/windows-docker/](bin/windows-docker/) | `docker-demo.ps1` 负责启停和检查。`start-docker-demo.cmd` 启动，`stop-docker-demo.cmd` 清理项目，`stop-docker-all.cmd` 还会关闭 Docker Desktop，**影响其他项目** |
| [deploy/compose.sh](deploy/compose.sh)、[check.py](deploy/check.py) | 提取 Compose 扩展配置、检查正式部署依赖 |
| [deploy/demo-init.py](deploy/demo-init.py) | 初始化 Demo 数据目录权限和 TURN 密钥 |
| [deploy/download_models.py](deploy/download_models.py) | 联网下载并校验部分模型，运行前核对脚本内的代理地址和模型清单 |
| [deploy/Caddyfile](deploy/Caddyfile)、[turnserver.conf.example](deploy/turnserver.conf.example) | HTTPS 反向代理与 TURN 配置示例 |

### 服务与源码

以下路径相对 [services/](services/)。阅读后端可从 [Studio 启动入口](services/studio/__main__.py) 和 [配置](services/studio/config.py) 开始。

| 目录 | 职责 |
| --- | --- |
| `studio/api/`、`studio/session/` | HTTP 接口、WebRTC 信令、会话管理、对话轮次和打断 |
| `studio/rtc/`、`studio/sip/`、`studio/media/` | WebRTC 传输、SIP 电话接入和共用音视频播放逻辑 |
| `studio/providers/`、`studio/diagnostics/` | 模型服务客户端、耗时统计、追踪和抓包 |
| `studio/renderer/`、`studio/avatar/` | 实时口型渲染、头像制作与管理 |
| `studio/web/`、`studio/assets/` | 浏览器页面、示例录音和头像库 |
| `studio/docker/`、`studio/requirements/` | Studio 镜像构建文件与 Python 依赖 |
| `funasr/`、`qwen/` | 语音识别和本地大语言模型 |
| `melotts/`、`mosstts/`、`kokoro/`、`common/tts/` | 三种语音合成服务和共用 HTTP、PCM 处理逻辑 |
| `renderer/` | 可选的批量口型视频渲染服务 |

## 文档与课程

- [文档总览与架构](docs/README.md) · [部署与使用](docs/deployment.md) · [SIP 接入](docs/sip.md)
- [外部 API](docs/api.md) · [模块接口](docs/modules.md) · [协议与术语](docs/protocols.md)
- [测试与弱网排查](docs/testing.md) · [诊断字段](docs/diagnostics.md) · [实验报告](docs/README.md#实验与联调记录)
- [Studio 服务端](services/studio/README.md) · [源码课程与学习进度](docs/course/README.md)
