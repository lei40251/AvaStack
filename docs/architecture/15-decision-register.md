# 决策表 15：首轮推荐与待确认项

## 如何读这张表

状态含义：

- **现状事实**：源码已经使用，但不代表满足生产要求。
- **建议待确认**：当前约束下的首选，经过讨论和 PoC 才能成为 ADR。
- **需要输入**：缺少硬件或产品信息，不能冻结。
- **暂不引入**：不是否定该技术，而是当前里程碑收益不足。

## 决策总表

| ID | 决策 | 当前实现 | 首轮建议 | 第二候选/退路 | 状态 |
| --- | --- | --- | --- | --- | --- |
| D-001 | Gateway 框架 | aiohttp | 从零实现FastAPI控制面 | 全aiohttp重新实现 | 全新实现已确认 |
| D-002 | ASR | 外部 FunASR 2-pass | 自托管 Paraformer 2-pass | Fun-ASR-Nano；必要时 WeNet | 需要 A/B |
| D-003 | LLM 模型 | 公网 `qwen-plus` | 4090先测Qwen3.5-9B | 27B量化；国产卡同模型重测 | 需要准确硬件 |
| D-004 | LLM Serving | 无自托管 | vLLM默认基线 | SGLang同模型挑战者 | 骨架已冻结vLLM；生产仍需PoC |
| D-005 | TTS | CosyVoice HTTP，权重未锁定 | Fun-CosyVoice3-0.5B | Qwen3-TTS | 需要 A/B |
| D-006 | Avatar | Wav2Lip/MuseTalk/Ultralight | 无GPU开发用Test Engine；GPU研究可用Wav2Lip；生产候选Ditto；单部署只选一个 | MuseTalk重新立项 | 单引擎启动已确认 |
| D-007 | Wav2Lip 商用 | 开源代码可选 | 仅开发/研究；生产需商业授权 | 生产只启用Ditto | 约束已确认 |
| D-008 | WebRTC 平面 | Avatar 内 aiortc | 开发可启动aiortc或本机LiveKit，生产多人/录制使用LiveKit；单部署只选一个 | 切换需重启 | 单后端启动已确认 |
| D-009 | 麦克风上行 | 浏览器 → Avatar → ASR | 启动Profile固定为aiortc直达或LiveKit Adapter订阅；按Pipeline留在Worker、直送变声或转ASR | 不按Session切换媒体实现 | 已确认 |
| D-010 | K8s 打包 | 无 | Helm | 企业强制时用Kustomize整体替换 | 已冻结Helm，禁止两套并存 |
| D-011 | 集群入口 | 无 | Envoy Gateway / Gateway API | 企业已有Traefik可ADR替换 | 默认已冻结 |
| D-012 | 实时状态存储 | 进程内 | Valkey；开发单例、生产Sentinel | 企业已有Redis HA可ADR替换 | 默认已冻结 |
| D-013 | 内部 mTLS | 无 | M1 不上 Mesh；M3 优先 Istio Ambient | Linkerd | 暂不引入 |
| D-014 | 用户身份 | 无完整认证 | 复用企业 OIDC；无则 Keycloak | authentik | 需要现网输入 |
| D-015 | TURN | 本机地址 + 静态测试凭据 | aiortc用coturn，LiveKit用其TURN | 可统一到独立coturn | Profile默认已冻结 |
| D-016 | 可观测后端 | 日志和局部计时 | OTel接口 + Grafana开源栈默认 | 企业已有后端或SigNoz | 接口已冻结；后端可替换 |
| D-017 | 离线任务队列 | 进程内线程池 | NATS JetStream | RabbitMQ Quorum Queue | 首版无离线任务，暂不引入 |
| D-018 | GPU 平台 | 固定 GPU 0 | NVIDIA与国产卡分运行时/镜像；整卡优先 | Volcano/vGPU共享 | 需要准确型号 |
| D-019 | 电话入口 | 当前项目无 | 默认不生成桥；仅电话原媒体进入AI时启用External Audio Bridge | PCM首选，RTP适配备选 | 不使用LiveKit SIP已确认；是否需要桥待确认 |
| D-020 | 录制/多人 | 当前项目无 | LiveKit Room；录制时另启Egress | aiortc仅一对一无房间录制 | 方向已确认 |
| D-021 | Avatar与媒体职责 | 当前实现同进程 | Avatar Media Worker内组合单一AvatarEngine和MediaAdapter | 未来共享内存/CUDA IPC需新ADR | 已冻结，不拆独立搬帧服务 |
| D-022 | 持久数据 | 当前项目无 | PostgreSQL/企业关系库 + S3兼容对象存储 | 按现有平台等价替换 | 生产录制前必须冻结 |
| D-023 | 资源租约Scope | 当前项目无 | SESSION绑定Orc/Avatar；按Pipeline用STREAM绑定ASR/Voice Conversion、TASK绑定LLM/TTS | 实测后可调整TTL，不改语义 | 已冻结 |
| D-024 | 浏览器业务事件 | 无统一推送契约 | Gateway SSE统一字幕、状态、动作结果、错误和打断确认 | 不按aiortc/LiveKit分别实现DataChannel语义 | 已冻结 |
| D-025 | 音频与VAD职责 | 旧实现分散在RTC/ASR | Avatar Worker解码并重采样到16 kHz；ASR流内VAD；Orc驱动Turn | Worker直连ASR只能在压测后另立ADR | 已冻结 |
| D-026 | AEC与双讲 | 未定义 | 浏览器请求AEC/降噪/自动增益并做真实声学双讲验收 | 无AEC终端需独立服务端方案ADR | 已冻结浏览器基线 |
| D-027 | 租约Owner | Gateway或Orc二义 | SESSION Owner为选中的Orc；ASR/LLM/TTS租约Owner为调用Orc；Voice Conversion STREAM Owner为持流Avatar Worker | Gateway只申请和失败清理 | 已冻结 |
| D-028 | 历史与删除 | 未定义 | 首版历史仅Orc内存；DELETE保留TERMINATED墓碑，Reaper到期Purge | 持久历史需新数据/隐私ADR | 已冻结 |
| D-029 | 无GPU LiveKit开发 | 当前项目无 | `dev-wsl-livekit-mock`启动本机LiveKit Server + Test Avatar；无Egress/真实模型/SIP/TURN | 默认仍用`dev-wsl-mock`减少依赖 | 已冻结 |
| D-030 | MediaAdapter装配 | 当前代码直接创建实现 | 部署Profile选择Provider；组合根注入统一接口，业务Worker无后端`if` | 组合专用镜像替代注册表 | 已冻结 |
| D-031 | Session Pipeline | 当前`flag=0`可原声直驱，但目标图只覆盖模型对话 | 创建时显式提交并冻结组合式`PipelineSpec`；产品预设映射到组合，与aiortc/LiveKit正交 | 需要切换任一维度时新建Session，不静默降级 | 已冻结 |
| D-032 | 流式变声 | 当前无 | 独立Voice Conversion Service；Avatar Worker持流并用同一输出PCM驱动口型与发布 | 具体模型由目标GPU/音色/许可证PoC冻结；失败不回退原声 | 协议已冻结，模型待决赛 |
| D-033 | 动作控制与自动适配 | 当前引擎私有行为分散 | 统一`AvatarAction`；API/文本/音频/空闲动作在Worker按channel和固定优先级仲裁，口型独立 | 首版Action Planner为规则/白名单模块，不新增远程模型服务 | 契约已冻结，动作白名单待确认 |

## 建议的首版组合

如果现在必须生成一个新项目骨架，但暂不采购生产硬件，建议先采用下面这组可替换默认值：

```text
控制面：FastAPI + gRPC AsyncIO + protobuf
ASR：FunASR Paraformer 2-pass Worker
LLM：4090先做Qwen3.5-9B + vLLM；27B量化分卡对照
TTS：Fun-CosyVoice3-0.5B Worker
变声：独立Voice Conversion Service；M1使用确定性Mock，生产模型经PoC后启用
Avatar：统一接口；Mock只选Test Engine，真实模型每次启动只选Wav2Lip或Ditto
媒体：每次启动只选aiortc或LiveKit；无GPU可用两种Mock Profile，默认aiortc；多人/录制生产Profile选择LiveKit
Pipeline：每个Session显式选择输入/对话/语音输出/动作策略；覆盖原声、变声、文本播报、AI语音/文本对话
动作：显式API、文本语义、音频反应和空闲动作统一为AvatarAction并由Worker仲裁
电话：默认不生成桥；电话原媒体确认进入AI后才启用External Audio Bridge和一次性媒体许可
状态：Valkey（开发单例，生产 Sentinel）
部署：Compose 开发；Helm + Kubernetes 生产
入口：Envoy Gateway 只承载 HTTP/gRPC；UDP 媒体单独入口
TURN：按aiortc/LiveKit实现返回短期凭据
观测：OpenTelemetry；后端先接现有 Prometheus/Grafana 或 SigNoz
GPU：NVIDIA与国产卡分镜像/运行时；首期整卡且不超卖
```

这套组合的价值是数据不出网、协议边界稳定并且开发Profile足够简单。它不声称Qwen3.5、CosyVoice或MuseTalk在所有公开榜单上第一。

## 不应进入首版关键路径的东西

- 不让 ASR 直接调用 LLM，也不让 TTS 直接调用 Avatar；Orc 保持唯一业务状态所有者。
- 不让 Gateway 转发持续 PCM、RTP 或视频帧。
- 不把实时 gRPC 流塞进 Kafka/NATS/RabbitMQ。
- 不因为上了 Kubernetes 就取消 Session-to-Avatar Worker 绑定。
- 不让 Mesh 自动重试非幂等生成流。
- 不使用共享静态 TURN 账号。
- 不把 Wav2Lip 开源权重作为商业生产默认。
- 不在没有真实容量报告前让ASR、LLM、TTS、Voice Conversion、Avatar随意共享同一GPU。

## PoC 一：模型决赛

### 固定输入

- 真实业务中文音频：安静、噪声、口音、专有名词、插话、网络断续。
- 对话测试集：短问答、知识库、拒答、敏感信息、连续 10 轮。
- TTS 文本：数字、日期、英文缩写、标点、长短句、情绪文本。
- 变声音频：目标音色、噪声、笑声/停顿、不同说话人、30分钟长流和中途取消。
- 数字人角色：至少男女各一、正脸/轻微侧脸、不同背景和说话速度。
- 动作场景：显式手势、文本语义、音频韵律以及同channel优先级冲突。

### 候选矩阵

| 领域 | 基线 | 挑战者 |
| --- | --- | --- |
| ASR | Paraformer 2-pass | Fun-ASR-Nano |
| LLM Serving | Qwen3.5-9B + vLLM | 27B量化；同权重再比SGLang |
| TTS | Fun-CosyVoice3-0.5B | Qwen3-TTS |
| Voice Conversion | 满足正式双向流契约的首个自托管候选 | 同硬件第二候选；模型名由PoC前置调研冻结 |
| Avatar | Wav2Lip GPU研究兼容 | Ditto动作生产候选 |

### 通过条件

- 每个候选都在相同 GPU、相同输入、相同并发下测试。
- 同时报告质量、首包、吞吐、显存、稳定性和许可证，不以单一平均分获胜。
- 取消后必须在规定时间释放计算和缓冲。
- 候选模型/Runtime按`TEST-AI-006`连续运行至少8小时且无显存持续增长、任务泄漏或流失活；这与`TEST-AI-005`的单Session两小时长会话是两项独立门禁。
- 结果写入 ADR，记录被淘汰候选及理由。

## PoC 二：媒体与多副本

媒体PoC必须分别启动两个Profile验证，不允许两种实现同时常驻：

1. 两个 Avatar Worker 副本，各自有唯一 `instance_id`。
2. Scheduler 创建 Session 时选择一个 Worker，并把 Binding 写入 Directory。
3. aiortc时Gateway将SDP转发给绑定Worker；LiveKit时Gateway创建Room并分别签发浏览器和Avatar Participant Token；两条路径的浏览器媒体都不经过Gateway。
4. 重复 offer、ICE restart 和短时断网仍回到同一 Worker。
5. Worker draining 后不接新 Session，旧 Session 完成或到期回收。
6. 在每个媒体Profile内运行原声、变声、文本播报、AI语音/文本对话和动作场景，证明媒体后端不改变Pipeline语义，且每个组合只申请最小模型资源。

aiortc通过后停止该Profile，再在普通开发机启动`dev-wsl-livekit-mock`：验证两名浏览器参与者和Test Avatar Worker Participant，不启动Egress。到生产集成阶段再用真实Avatar验证Egress录制。只有D-019确认启用时，才追加现有SIP系统经有效媒体许可和External Audio Bridge双向通话。

## PoC 三：开发到生产不改业务代码

验收同一个镜像和同一套业务代码依次运行：

```text
WSL进程 + Compose基础设施 dev-wsl-mock
  ↔ WSL本机LiveKit + Compose基础设施 dev-wsl-livekit-mock
  → Compose local-gpu-aiortc
  → Kubernetes single-node
  → Kubernetes multi-replica
```

切换时只允许修改 Profile、Secret、DNS、证书、副本和资源声明。Gateway/OpenAPI、gRPC proto、Orc 状态机和 Worker 适配器调用方向不得修改。

## 当前最需要确认的输入

| 输入 | 为什么会改变结论 | 没有输入时的默认假设 |
| --- | --- | --- |
| GPU 型号、显存、数量、单机卡数 | 决定模型、镜像和可用推理引擎 | 4090按24GB整卡测9B，不承诺27B并发 |
| 目标并发与 P95 首音目标 | 决定 Worker 数量、队列和容量策略 | 使用规格 07 的暂定 SLO |
| Ditto动作清单与控制协议 | 决定动作事件、角色资产和验收 | 先定义表情/头部/手势最小集合 |
| 目标变声音色、模型候选与音色授权 | 决定Voice Conversion模型、GPU、质量和可用Profile | M1只启用确定性Mock，生产能力保持关闭 |
| 是否有企业 AD/LDAP/OIDC | 决定是否部署 Keycloak/authentik | 保留 OIDC 接口，不自建账号系统 |
| 录制类型与存储 | 决定Egress模式、容量和留存 | 分轨音频+合成画面，内网对象存储待定 |
| 电话原媒体是否进入AI及SIP媒体层PCM/RTP能力 | 决定是否生成Bridge以及转码和防火墙 | 默认不生成；确认需要后首选双向gRPC PCM |
| 商业交付地区和法务要求 | 决定模型/数据/字体/音色许可证 | 所有制品在进生产前逐项审查 |

## 正式冻结方式

建议按以下顺序讨论并生成 ADR：

1. D-018 GPU准确型号与容量边界。
2. D-006 Ditto动作集合与Wav2Lip授权边界。
3. D-002/D-003/D-005/D-032 模型决赛。
4. D-019是否需要电话媒体桥、D-020录制类型、D-022持久存储。
5. D-014 身份接入。
6. 其余平台组件。

这些决策涉及 GPU 成本、许可证和分布式状态。正式冻结前应使用高强度架构审查，并把 PoC 原始数据附到 ADR；当前页面只作为讨论基线。媒体和电话的已确认边界见[规格 16](16-media-telephony-profiles.md)。
