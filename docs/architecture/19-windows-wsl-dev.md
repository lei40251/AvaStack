# 规格 19：Windows + WSL2 + Docker无GPU开发环境

## 已确认的开发机基线

首版唯一受支持的个人开发环境冻结为：

```text
Windows普通笔记本
├── Windows浏览器和编辑器
├── WSL2 Linux发行版
└── Docker Desktop：WSL2 backend + Linux containers

GPU：无
真实模型：不启动
媒体：默认aiortc一对一；可选本机LiveKit房间集成
模型实现：全部使用协议兼容Mock
```

开发机不需要安装CUDA、NVIDIA Container Toolkit、FunASR、vLLM、CosyVoice、Wav2Lip或Ditto。任何Mock Profile如果尝试请求GPU、加载真实权重或访问公网模型API，必须启动失败。

Docker Desktop必须启用`Use WSL 2 based engine`和当前Linux发行版的WSL Integration。不要在同一个WSL发行版中另外安装一套Docker Engine，避免Docker CLI连接到错误daemon。官方当前建议WSL至少为2.1.5并保持更新；实际版本由`make doctor`记录，不在代码中猜测。[Docker Desktop WSL2说明](https://docs.docker.com/desktop/features/wsl/)

## Windows、WSL和Docker的职责

| 层 | 负责 | 不负责 |
| --- | --- | --- |
| Windows | Docker Desktop、浏览器、编辑器、系统防火墙 | 运行项目Python/Node命令、保存Linux构建缓存 |
| WSL2 | Git仓库、Make、uv、Python进程、aiortc媒体进程；可选本机LiveKit Server进程 | 安装Docker Engine、加载GPU模型 |
| Docker Compose | Valkey等基础设施和需要隔离的工具容器 | 在默认Mock Profile中承载aiortc UDP进程 |

项目必须克隆到WSL Linux文件系统，例如：

```text
/home/<user>/workspace/xavatar-next
```

禁止把日常仓库放在`/mnt/c/...`后再从WSL运行Git、uv、npm或Docker bind mount。Docker和Microsoft都建议Linux工具使用WSL文件系统，否则文件I/O和热更新事件会明显变差。[Docker WSL文件建议](https://docs.docker.com/desktop/features/wsl/best-practices/)、[Microsoft WSL文件系统建议](https://learn.microsoft.com/en-us/windows/wsl/filesystems)

Windows编辑器通过WSL远程模式打开仓库；临时查看可以使用`\\wsl.localhost\<发行版>\home\...`，不要用Windows工具在该路径执行`node_modules`、Git批处理或构建循环。

## 为什么Mock应用进程运行在WSL

HTTP/gRPC服务放进容器很容易，但aiortc需要产生浏览器可以回连的ICE/UDP候选。Docker Desktop对Linux容器使用独立虚拟网络，Windows不能直接按容器IP访问；仅发布HTTP端口不足以保证aiortc随机UDP候选可达。

因此默认开发Profile采用：

```mermaid
flowchart LR
    Browser["Windows浏览器"] <-->|"localhost + WebRTC"| Apps["WSL应用进程组"]
    Apps -->|"localhost:6379"| Valkey["Docker：Valkey"]
    Browser -->|"localhost:5173"| Web["Docker：Vite Web"]
    Browser -->|"localhost:8080 HTTPS/HTTP开发入口"| Apps
```

Vite容器只向Windows浏览器提供静态开发资源；页面加载后的API、SSE和WebRTC请求由浏览器直接访问WSL的`localhost:8080`及媒体候选。容器内的`localhost`绝不用于访问WSL Gateway；如果将来确需Vite服务端代理，必须显式配置并由Doctor验证宿主地址，不能沿用本图的浏览器路径假设。

Gateway、Orchestrator、Scheduler、Directory、模型Mock和Test Avatar Worker都由WSL里的同一个开发监督器启动，但仍是独立进程并使用正式HTTP/gRPC协议。它们不能通过Python import互相短路。

Windows通常可以通过`localhost`访问WSL中监听的服务；`make doctor-media`必须实际验证当前机器的localhost转发和UDP候选，不能仅检查配置。[Microsoft WSL网络说明](https://learn.microsoft.com/en-us/windows/wsl/networking)

如果企业VPN或防火墙破坏WSL NAT，优先修复/启用受支持的WSL网络模式并重新运行Doctor；不要把生产代码改成Windows专用分支。Windows 11可评估mirrored networking，但它不是项目业务逻辑的一部分。

## WSL最小依赖

WSL只安装开发入口工具：

```text
git
make
ca-certificates
Python 3.12
uv
Docker CLI和Compose插件：由Docker Desktop WSL Integration提供
```

Node/npm、buf/protoc等默认通过版本锁定的工具容器运行，不要求Windows或WSL全局安装。模型服务在后续GPU服务器使用各自镜像，不污染这台开发笔记本。

`make doctor`必须检查并输出：

```text
OS/WSL版本和WSL2模式
Docker Server/Client和Compose版本
当前Docker context
项目是否位于WSL文件系统
Python/uv/git/make版本
8080、5173、50051-50053、50101-50105、50110和6379是否冲突；选择LiveKit开发Profile时再检查7880/TCP、7881/TCP和7882/UDP
可用磁盘、内存和Docker daemon状态
GPU不可用或未请求
```

Doctor只输出环境事实和修复建议，不自动修改Docker Desktop、Windows防火墙、WSL配置或用户文件。

## 默认aiortc Mock Profile

配置文件固定为`config/profiles/dev-wsl-mock.yaml`：

```yaml
profile: dev-wsl-mock

runtime:
  media_backend: aiortc
  avatar_engine: test
  execution: wsl-processes

accelerator:
  required: false
  visible_devices: none

security:
  internal_mtls: false

scheduler:
  implementation: static
  bindings:
    orchestrator: 127.0.0.1:50051
    avatar: 127.0.0.1:50104
    asr: 127.0.0.1:50101
    llm: 127.0.0.1:50102
    tts: 127.0.0.1:50103
    voice_conversion: 127.0.0.1:50105

services:
  scheduler: 127.0.0.1:50052
  session_directory: 127.0.0.1:50053

storage:
  realtime_url: redis://127.0.0.1:6379/0

features:
  voice_conversion: true
  text_input: true
  avatar_action: true
  audio_reactive_motion: true
  text_semantic_motion: true
  recording: false
  multi_participant: false
  external_audio_ingress: false

webrtc:
  bind_host: 0.0.0.0
  public_mode: wsl-localhost
  ice_servers: []

auth:
  implementation: dev-oidc
  issuer: http://127.0.0.1:50110

network:
  allow_public_egress: false
```

`avatar_engine=test`只存在于Mock Profile，用确定性测试图案、同步标记和音频输出替代Wav2Lip/Ditto。它不改变生产允许的`wav2lip | ditto`选择。

开发Profile默认不启动TURN：浏览器和aiortc都在同一台机器，先验证直接候选。TURN、丢包和ICE恢复在独立网络测试Profile中验证。若本机网络策略必须使用TURN，新增`dev-wsl-mock-turn`覆盖并启动coturn，不能静默改变默认路径。

dev-wsl-mock不启动PostgreSQL：Gateway使用种子化的内存租户/角色目录，与生产仓储实现同一接口；写入类操作仅作用于内存或返回FEATURE_DISABLED。

## 可选LiveKit Mock Profile

普通无GPU笔记本也可以运行LiveKit Server。LiveKit Server的主要资源边界是CPU和网络；真正需要GPU的是Ditto/Wav2Lip等数字人推理。本Profile仍使用`test_avatar`，所以只增加房间媒体路径，不增加CUDA或模型权重。[LiveKit自托管部署说明](https://docs.livekit.io/transport/self-hosting/deployment/)

配置文件固定为`config/profiles/dev-wsl-livekit-mock.yaml`，并与默认Profile互斥：

```yaml
profile: dev-wsl-livekit-mock

runtime:
  media_backend: livekit
  avatar_engine: test
  execution: wsl-processes

accelerator:
  required: false
  visible_devices: none

security:
  internal_mtls: false

scheduler:
  implementation: static
  bindings:
    orchestrator: 127.0.0.1:50051
    avatar: 127.0.0.1:50104
    asr: 127.0.0.1:50101
    llm: 127.0.0.1:50102
    tts: 127.0.0.1:50103
    voice_conversion: 127.0.0.1:50105

services:
  scheduler: 127.0.0.1:50052
  session_directory: 127.0.0.1:50053

storage:
  realtime_url: redis://127.0.0.1:6379/0

features:
  voice_conversion: true
  text_input: true
  avatar_action: true
  audio_reactive_motion: true
  text_semantic_motion: true
  recording: false
  multi_participant: true
  external_audio_ingress: false

livekit:
  ws_url: ws://127.0.0.1:7880
  server_config_file: .local/livekit/livekit.yaml
  api_key_file: .local/secrets/livekit-api-key
  api_secret_file: .local/secrets/livekit-api-secret

auth:
  implementation: dev-oidc
  issuer: http://127.0.0.1:50110

network:
  allow_public_egress: false
```

`make bootstrap-dev`下载经过版本锁定和校验和验证的LiveKit Linux制品到项目缓存，并在被Git忽略的`.local/`生成本机配置和随机API凭据；Secret文件权限必须为`0600`。生成的LiveKit配置只启用`7880/TCP`信令、`7881/TCP` ICE兜底和`7882/UDP` ICE mux，关闭TURN、Ingress、Egress和SIP。`rtc.udp_port`存在时不再同时配置UDP范围；LiveKit的标准端口含义见[官方端口说明](https://docs.livekit.io/transport/self-hosting/ports-firewall/)。

LiveKit作为WSL原生进程运行，不放进默认Docker Desktop网络。`make doctor-media`必须从Windows浏览器实际验证WebSocket、ICE/UDP或ICE/TCP候选可达；如果WSL NAT、VPN或防火墙导致失败，Doctor输出诊断并拒绝显示Ready，不能仅因`7880`可访问就认为媒体已经通。官方`livekit-server --dev`可用于手工排障，但项目标准命令使用锁定版本和项目生成凭据，不依赖其公开默认凭据。[LiveKit本地开发](https://docs.livekit.io/transport/self-hosting/local/)

Gateway是唯一读取本地LiveKit API key/secret的应用，用它创建Room并签发短期、绑定Room/identity/角色的Participant Token。Avatar Worker只接收其Session的短期Token，内置LiveKit客户端以`avatar:<session_id>`身份加入Room；它不读取管理员Secret。浏览器和Avatar Worker分别连接LiveKit，不经过Gateway转发媒体。

## Mock服务行为

所有Mock是独立gRPC服务进程并复用正式生成桩：

| 服务 | 正常场景 | 可注入场景 |
| --- | --- | --- |
| `scripted_asr` | 按虚拟时间输出`SPEECH_START/END`、partial、revision和唯一final | 无final、错误边界、超时、断流、错误、迟到事件 |
| `scripted_llm` | 按固定token序列和间隔输出delta/finish | 首token超时、中途失败、取消后迟到token |
| `tone_tts` | 输出可校验频率、时长和sequence的24 kHz PCM | 首包延迟、缺块、格式错误、中途失败 |
| `scripted_voice_conversion` | 把输入变换为可验证音色标记的24 kHz PCM，保留连续sequence/timebase | 首包延迟、断流、格式错误、取消后迟到输出、profile不支持 |
| `test_avatar` | 对原声、变声和TTS把最终驱动源/sequence编码进同步帧；输出动作channel/source/仲裁元数据 | 帧积压、旧generation、强制flush、编码失败、错误驱动源、动作能力不足/冲突 |
| `dev_oidc` | 签发仅本机可用的短期测试JWT | 过期、错误租户、错误角色和签名失败 |

场景由版本化YAML选择，而不是在测试代码里临时patch：

```yaml
scenario: standard-conversation
seed: 20260813
asr:
  speech_start_ms: 20
  partials: ["你", "你好"]
  final: "你好"
  final_delay_ms: 120
  speech_end_ms: 140
llm:
  deltas: ["你", "好，", "很高兴见到你。"]
  interval_ms: 40
tts:
  first_chunk_delay_ms: 80
avatar:
  fps: 25
```

原声直驱使用独立确定性场景，且必须断言模型Mock调用数为零：

```yaml
scenario: direct-audio
seed: 20260813
pipeline:
  input_mode: LIVE_AUDIO
  conversation_mode: BYPASS
  speech_output_mode: PASSTHROUGH
  motion_mode: AUDIO_REACTIVE
avatar:
  fps: 25
  embed_input_sequence: true
assert:
  orchestrator_pcm_messages: 0
  asr_calls: 0
  llm_calls: 0
  tts_calls: 0
```

变声、文本和动作使用独立场景，并断言资源与仲裁结果：

```yaml
scenario: voice-text-actions
seed: 20260814
pipelines:
  voice_changed:
    input_mode: LIVE_AUDIO
    conversation_mode: BYPASS
    speech_output_mode: VOICE_CONVERSION
    motion_mode: AUDIO_REACTIVE
  text_presenter:
    input_mode: TEXT
    conversation_mode: BYPASS
    speech_output_mode: TTS
    motion_mode: TEXT_SEMANTIC
voice_conversion:
  profile_id: test-robot
  marker_hz: 777
actions:
  - {source: AUDIO, channel: GESTURE, name: beat, at_ms: 400}
  - {source: TEXT, channel: GESTURE, name: explain, at_ms: 400}
  - {source: API, channel: GESTURE, name: wave, at_ms: 400}
assert:
  published_audio_source: VOICE_CONVERSION
  lip_sync_audio_source: VOICE_CONVERSION
  gesture_winner: API
  text_presenter_asr_calls: 0
```

虚拟时间、固定seed和测试输入必须保证同一场景可重复。Mock不得全部瞬时返回成功，也不得因为没有GPU而跳过deadline、背压、generation、取消或音频格式校验。

## 标准命令

开发人员只需要在WSL仓库根目录执行：

```bash
make doctor              # 只读检查环境
make bootstrap-dev       # 创建本地配置、同步锁定依赖、构建/拉取开发制品
make dev-mock            # 启动Valkey、Web和全部WSL Mock应用进程
make dev-livekit-mock    # 互斥启动本机LiveKit + 同一套Mock应用进程
make dev-status          # 显示进程、端口、health和当前Mock场景
make test-smoke          # 登录、建Session、WebRTC和标准对话闭环
make test-direct-audio   # 原声直驱闭环并证明没有模型调用
make test-pipelines      # 原声、变声、文本、AI语音/文本组合及最小资源调用
make test-actions        # 显式、文本、音频动作能力、幂等和仲裁
make test-livekit-smoke  # Room、controller/viewer、Avatar Participant和轨道闭环
make test-contract       # 所有Mock执行正式服务契约
make test-e2e            # 状态机、打断、幂等和Gateway切换
make dev-logs            # 聚合日志但不输出token、PCM或完整提示词
make dev-stop            # 优雅停止应用进程和Compose基础设施
make dev-reset           # 仅删除带本项目dev标签的Valkey volume和生成缓存
```

`make dev-mock`和`make dev-livekit-mock`必须可重复执行：相同Profile已运行时返回当前状态；另一个媒体Profile已运行时拒绝启动并提示先执行`make dev-stop`，不能启动第二套媒体服务。进程监督器负责PID、信号转发、启动顺序和失败联动；任一核心Mock未ready时整体命令返回非零。

`make dev-reset`是有损操作，必须先显示将删除的明确Compose project和named volume，并要求显式`CONFIRM_DEV_RESET=1`；禁止使用宽泛目录、未解析变量或Docker全局prune。

## 启动顺序和完成条件

```text
make dev-mock
  1. 校验dev-wsl-mock配置和端口
  2. docker compose启动Valkey与Web工具容器
  3. 等待Valkey健康
  4. 启动Directory和Static Scheduler
  5. 启动ASR/LLM/TTS/Voice Conversion/Dev OIDC Mock
  6. 启动Orchestrator和Test Avatar Worker
  7. 启动Gateway
  8. 执行ready聚合和media doctor
  9. 输出唯一访问地址：http://localhost:5173
```

LiveKit路径使用独立启动序列：

```text
make dev-livekit-mock
  1. 校验dev-wsl-livekit-mock配置、凭据权限和端口
  2. docker compose启动Valkey与Web工具容器
  3. 等待Valkey健康
  4. 启动锁定版本的WSL本机LiveKit Server并等待API/媒体ready
  5. 启动Directory、Static Scheduler、模型Mock和Dev OIDC
  6. 启动Orchestrator和LiveKit Test Avatar Worker
  7. 启动Gateway
  8. 创建探测Room，分别加入controller、viewer和Avatar Participant并收发测试轨
  9. 输出唯一访问地址：http://localhost:5173
```

只有以下全部成立，才显示`DEV READY`：

- 所有应用进程和Valkey健康。
- Docker没有请求GPU，未启动真实Runtime、Egress、PostgreSQL、对象存储或External Audio Bridge；默认Profile也没有LiveKit进程，可选Profile只有一个锁定版本的本机LiveKit Server进程。
- Windows浏览器可以访问Web和Gateway。
- 当前选择的媒体路径完成一次本机ICE/DTLS/SRTP建立并收到测试音视频帧：aiortc路径验证直连PeerConnection；LiveKit路径验证controller/viewer/Avatar三个Participant和正确轨道权限。
- 标准Mock场景完成`ASR final → LLM delta → TTS PCM → Avatar frame`。
- 原声直驱场景完成`浏览器音频 → Avatar Worker → 原声音频 + Avatar frame`，并证明Orc PCM与ASR/LLM/TTS调用数均为零。
- 变声场景完成`浏览器音频 → Voice Conversion Mock → 同源口型/变声音频 + Avatar frame`，无ASR/LLM/TTS调用且失败不回退原声。
- 文本播报和AI文本对话都完成同步音视频，分别证明只调用TTS或LLM+TTS且不申请ASR。
- 显式API、文本和音频动作产生确定性的accepted/rejected/completed与仲裁元数据，重复action_id不重复执行。
- 浏览器SSE收到语音边界派生的Turn状态、ASR字幕和终态；Bearer Token不出现在URL或日志中。
- 浏览器实际请求AEC/降噪/自动增益；确定性回声注入不产生伪用户Turn，插话仍能打断。
- 关闭Session后进程数、租约和队列回到基线。
- 容器和应用无公网模型API访问。

## 笔记本资源边界

默认Mock不设“必须拥有某个固定内存”的伪硬件门槛。`make doctor`根据实际机器报告可用资源，Compose和应用配置使用有界限制：

```text
Valkey maxmemory：256 MiB
每个Mock最大并发流：4
开发Session上限：2
视频：640×360、15 FPS测试图案
单Session最长：30分钟
所有实时队列：有界
```

若资源不足，减少视频尺寸、帧率和Mock并发，但不得关闭协议校验或把多个正式服务改成进程内直接调用。开发SLO只用于发现明显回归，不代表真实GPU生产时延。

## 开发机安全边界

- Gateway、Web、Dev OIDC、Valkey和可选LiveKit只绑定本机/WSL开发路径，不允许发布到局域网。
- `.env.local`、本地JWT私钥和测试用户不提交Git、不进入镜像。
- Dev OIDC Token必须使用独立issuer、短TTL和明显的`dev` key id，生产Profile拒绝加载。
- Docker socket不挂载进任何项目应用容器。
- Mock默认禁止公网出口；`bootstrap-dev`下载依赖与运行期出网分开审计。
- 日志不记录Authorization、完整SDP凭据、PCM、完整提示词或回复。

## 与生产保持不变的内容

开发环境改变的是进程位置、模型实现和副本数，不改变：

- OpenAPI和protobuf。
- Gateway、Orchestrator和Scheduler业务代码。
- Session/Turn/generation/Lease状态机。
- 不可变组合式`PipelineSpec`、唯一音频驱动源和各自最小资源路径。
- `AvatarAction`能力协商、动作状态机、来源优先级和媒体时间轴仲裁。
- ASR、LLM、TTS、Voice Conversion和Avatar Worker网络边界。
- 配置Schema、错误码、健康检查和可观测字段。

两个无GPU媒体Profile也保持相同Gateway、Orc、模型Mock、Session状态机和Avatar Worker核心代码；只由部署组合根注入不同MediaAdapter并增减LiveKit Server进程。LiveKit Profile中的Avatar Worker内置LiveKit客户端，aiortc Profile中的Avatar Worker内置PeerConnection，两者不会在同一进程内同时激活。

进入`local-gpu-aiortc`时，真实模型运行在独立GPU服务器或后续GPU开发机上；这台Windows笔记本仍可以作为浏览器和控制面客户端，不要求为了接入真实模型安装CUDA。
