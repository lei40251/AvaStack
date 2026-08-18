# 规格 07：需求、范围与SLO

## 文档地位

本页和规格 08–12共同构成 AvaStack 下一代私有化项目的首版可执行规格。规范关键词含义如下：

- **MUST / 必须**：实现和验收不可缺少。
- **SHOULD / 应该**：默认实施；不实施时必须记录架构决策、理由和补偿措施。
- **MAY / 可以**：可选能力，不作为首版验收阻断项。

数值前标记“默认”的参数是为了让项目可以直接生成和测试，并不冒充已经确认的生产容量。立项后可以调整，但变更必须同步配置、测试数据和验收阈值。

## 产品目标

在完全私有化的内网环境中提供组合式实时数字人能力。Session用不可变`PipelineSpec`独立选择输入（实时/外部音频或文本）、对话（绕过或LLM）、语音输出（原声、变声或TTS）和动作策略（手工、音频反应、文本语义或混合），覆盖原声直驱、变声驱动、文本播报、AI语音/文本对话。接口动作可叠加在任何Pipeline，自动动作与显式动作统一仲裁；终端始终接收与最终实际播放音频同步的数字人视频。所有模型自托管，用户语音、文本、合成/变声音频和视频不得依赖公网模型服务。现有电话原媒体接入是条件扩展，不是核心链路默认前提。

系统必须支持从单副本开发环境平滑演进到多副本生产环境，服务接口和业务编排代码不因副本数变化而分叉。

## 首版范围

### 功能需求

| 编号 | 要求 | 验收入口 |
| --- | --- | --- |
| FR-001 | 浏览器必须能够创建、查询、关闭实时数字人Session | TEST-E2E-001 |
| FR-002 | 浏览器必须通过 WebRTC 上行麦克风音频并接收数字人音视频 | TEST-E2E-001、TEST-NET-001 |
| FR-003 | `LIVE_AUDIO + LLM_CHAT + TTS`的Orc必须完成 `ASR final → LLM token → 分句 → TTS PCM → Avatar` 流水线 | TEST-E2E-002 |
| FR-004 | ASR 必须支持流式音频输入、partial 和 final 文本输出 | TEST-CT-004 |
| FR-005 | LLM 必须支持增量 token 输出及取消 | TEST-CT-005 |
| FR-006 | TTS 必须支持流式 PCM 输出及取消 | TEST-CT-006 |
| FR-007 | Avatar Worker 必须接收流式 PCM/控制事件并输出 WebRTC 音视频 | TEST-CT-007 |
| FR-008 | 存在LLM/TTS生成Turn时，用户开始新一轮讲话必须能中断上一轮LLM、TTS和数字人播放；无生成Turn的直驱Pipeline必须拒绝不适用的`INTERRUPT` | TEST-E2E-003、TEST-CT-020 |
| FR-009 | Scheduler 必须按`SESSION/STREAM/TASK` Scope返回实例绑定与租约；不得为静音Session长期占住LLM/TTS容量 | TEST-CT-002 |
| FR-010 | Session Directory 必须使任意 Gateway 实例可查询会话绑定 | TEST-E2E-004 |
| FR-011 | 每种模型服务必须允许部署一个或多个副本；流式会话必须保持正确粘性 | TEST-HA-001 |
| FR-012 | 系统必须提供健康、就绪、摘流、指标和结构化日志接口 | TEST-OPS-001 |
| FR-013 | Windows普通笔记本 + WSL2 + Docker Desktop开发环境必须能用协议兼容Mock完成无GPU端到端闭环；不得加载真实模型或访问公网模型API | TEST-DEV-001、TEST-E2E-000 |
| FR-014 | 启动 Profile 必须且只能选择 `aiortc` 或 `livekit` 一个媒体后端，客户端和单个 Session 不得动态选择；业务代码只依赖统一MediaAdapter，部署组合根按Profile装配实现 | TEST-CT-009、TEST-E2E-006、TEST-E2E-014 |
| FR-015 | `aiortc` Profile只支持一对一开发；多人、服务器端房间录制或可选外部电话媒体桥必须使用`livekit` Profile | TEST-E2E-006、TEST-E2E-007 |
| FR-016 | 若首版确认“电话原媒体进入AI”，现有SIP Server必须在自身终止SIP后，通过可选External Audio Bridge接入；否则不得生成或启动该扩展 | TEST-E2E-008、TEST-SEC-008（条件门禁） |
| FR-017 | 启用External Audio Bridge时，Gateway必须负责业务许可和一次性媒体许可；未启用时相关API必须不存在或返回`FEATURE_DISABLED` | TEST-CT-011、TEST-E2E-009（条件门禁） |
| FR-018 | 真实模型 Profile 必须且只能选择 Wav2Lip 或 Ditto 一个数字人引擎；Mock/CI允许选择不加载模型的`test`引擎；未选中的引擎不得启动或占用显存 | TEST-CT-010、TEST-DEV-002 |
| FR-019 | 下一代项目必须全新实现，不以现有代码、目录、配置或行为兼容为验收目标 | TEST-ARC-001 |
| FR-020 | LiveKit多人首版必须区分`controller`与`viewer`；只有一个经Gateway授权的controller音轨可驱动当前Session，并按Pipeline进入原声、变声或ASR路径；viewer默认只订阅，不得把全房间混音送入任一路径 | TEST-E2E-010、TEST-SEC-011 |
| FR-021 | 开发和生产必须保持相同OpenAPI/protobuf、服务网络边界和状态机；Mock服务不得通过进程内import绕过RPC | TEST-DEV-003、TEST-ARC-001 |
| FR-022 | Gateway必须提供与媒体Profile无关的下行SSE事件流；公共事件包括Session、动作、错误和结束，字幕、Turn、打断、ASR或变声状态只在对应Pipeline适用时发送 | TEST-CT-013、TEST-E2E-011 |
| FR-023 | Avatar Worker必须把浏览器WebRTC音频解码并有状态重采样为16 kHz PCM；按Pipeline在Worker内原声直驱、直送Voice Conversion或交给ASR；TTS和Voice Conversion到Avatar的跨服务输出保持24 kHz PCM | TEST-CT-014、TEST-CT-021 |
| FR-024 | ASR负责已建立识别流内的VAD和端点检测；Orc负责根据语音边界驱动Turn状态，普通静音不得造成STREAM租约抖动 | TEST-CT-015、TEST-E2E-012 |
| FR-025 | 浏览器采集默认必须请求AEC、降噪和自动增益，并验证TTS播放期间的双讲/打断不会把系统回复识别成用户语音 | TEST-E2E-013 |
| FR-026 | 每个租约必须只有一个续租者；Scheduler创建SESSION租约时把选中的Orc记录为Owner，Gateway只申请/失败清理而不续租；ASR/LLM/TTS租约由实际调用Orc持有，Voice Conversion STREAM由实际持流Avatar Worker持有 | TEST-CT-016、TEST-HA-008 |
| FR-027 | 所有运行Profile必须通过同一`config/schema.json`强类型校验；文档允许的字段必须在Schema中，未知字段和矛盾组合必须启动失败 | TEST-CT-017 |
| FR-028 | 首版完整对话历史只保存在绑定Orc的Session内存，Orc故障时明确结束/重建且不得从LLM实例缓存静默恢复 | TEST-CT-019、TEST-HA-004 |
| FR-029 | 外部DELETE必须CAS进入终止流程并保留墓碑；物理删除只能由留存期后的内部Reaper执行 | TEST-CT-018、TEST-SEC-007 |
| FR-030 | 启用录制 Profile 时，系统必须通过 LiveKit Egress 录制包含数字人输出的房间，录制索引持久化、可追溯并可删除 | TEST-E2E-007、TEST-SEC-010 |
| FR-031 | 无GPU开发机必须同时提供轻量`aiortc + test`基线和可选`livekit + test`房间集成Profile；后者只增加本机LiveKit Server，不得启动真实模型、Egress、SIP、External Audio Bridge或TURN | TEST-DEV-006、TEST-E2E-014 |
| FR-032 | 创建Session必须显式提交并冻结`PipelineSpec`四个模式字段；系统按允许组合申请最小资源，禁止组合在分配GPU前失败，同一Session不得静默切换或降级驱动源 | TEST-CT-020、TEST-E2E-015 |
| FR-033 | `LIVE_AUDIO + BYPASS + VOICE_CONVERSION`必须由绑定Avatar Worker持有Voice Conversion STREAM，并用返回的同一份24 kHz PCM同时驱动口型/自动动作和发布变声音频；失败不得静默回退原声 | TEST-CT-021、TEST-E2E-016 |
| FR-034 | `TEXT_INPUT`必须作为`input_mode=TEXT`的正式生产入口；`BYPASS`直接进入TTS，`LLM_CHAT`先进入LLM，文本路径不得申请ASR | TEST-CT-022、TEST-E2E-017 |
| FR-035 | Gateway必须提供任意Pipeline可用的`AVATAR_ACTION`接口，完成租户权限、角色能力、白名单、参数上限和`action_id`幂等校验；Worker必须返回accepted/rejected/completed，不支持时不得静默忽略 | TEST-CT-023、TEST-E2E-018 |
| FR-036 | `AUDIO_REACTIVE`必须从最终实际发布PCM/韵律本地生成动作，`TEXT_SEMANTIC`必须由Orc Action Planner从输入或回复文本生成动作；两者均使用统一`AvatarAction`且不能直接调用引擎私有API | TEST-CT-024、TEST-E2E-019 |
| FR-037 | Avatar Worker必须按channel确定性仲裁动作，固定顺序为系统/安全 > 显式API > 文本语义 > 音频反应 > 空闲；口型独立推进，动作使用媒体时间轴并有界排队 | TEST-CT-024、TEST-E2E-019 |

### 首版不包含

- 多地域主动-主动和跨机房无感切换。
- 正在生成的 LLM token 流或正在渲染的数字人会话无缝迁移。
- 公网 SaaS 模型兜底。
- 自动计费、商业配额结算和开放平台开发者门户。
- 录制内容审核工作台和模型训练平台。录制接入首版范围，但长期归档策略仍由业务确认。
- 离线Avatar角色生成链路和离线任务队列：首版实时链路只消费预生成角色资产；引入离线生成时必须另立ADR并做GPU容量隔离。
- Avatar Worker 双机热备。
- 多人同时抢话、每人独立ASR/字幕和自动说话权仲裁；首版多人是“一名controller驱动AI，其他viewer观看”。

这些能力若后续加入，必须通过新 ADR 和接口版本演进，不能改变首版接口的既有语义。

## 用户与信任边界

| 角色 | 能力 |
| --- | --- |
| 终端用户 | 创建和使用自己的会话、主动关闭会话 |
| 业务调用方 | 通过服务身份创建指定角色/音色的会话，查询本租户状态 |
| 运维人员 | 查看运行指标和健康状态、执行摘流和受审计的运维动作 |
| 平台管理员 | 管理租户、模型路由策略、角色和资源配额 |

所有业务资源必须归属 `tenant_id`。Gateway 必须完成用户/服务身份认证和租户授权，内部服务不能信任浏览器自行提交的 `tenant_id`。

## 默认工作负载

以下是生成项目和首轮压测使用的默认 Profile：

| 参数 | 开发 Profile | 生产基线 Profile |
| --- | ---: | ---: |
| 同时在线会话 | 2 | 100 |
| 同时讲话/生成会话 | 1 | 30 |
| 单会话最长时长 | 30分钟 | 2小时 |
| 麦克风音频 | 浏览器WebRTC Opus；Worker规范化为PCM S16LE、16 kHz、单声道、20 ms/帧 | 相同 |
| TTS→Avatar音频 | PCM S16LE、24 kHz、单声道、20 ms/帧 | 相同 |
| 下行视频 | Mock测试图案640×360、15 FPS | 720p、25 FPS、H.264，允许自适应降级 |
| LLM最大上下文 | 8k token | 8k token，按模型组配置 |
| 单轮用户语音上限 | 60秒 | 60秒 |
| 会话空闲超时 | 5分钟 | 5分钟 |
| Pipeline | 测试覆盖原声、变声、文本播报、AI语音/文本对话和手工/自动动作 | 所有获准组合可用，`PipelineSpec`创建后不可变 |

100/30 是平台验收负载，不代表一个 GPU 实例必须承载全部请求。Scheduler 根据模型实测容量决定所需副本数。

## 时延与可用性目标

所有时延取服务端单调时钟，按同一个 `trace_id` 聚合。生产基线在内网客户端、正常网络（RTT≤30 ms、丢包≤0.5%）及已预热模型条件下测量。

| 编号 | 指标 | 默认目标 |
| --- | --- | --- |
| NFR-LAT-001 | 用户停顿到 ASR final | P95 ≤ 500 ms |
| NFR-LAT-002 | Orc提交请求到 LLM 首 token | P95 ≤ 400 ms |
| NFR-LAT-002A | LLM首token到首个可合成分句提交TTS | P95 ≤ 300 ms |
| NFR-LAT-003 | Orc提交分句到 TTS 首个 PCM 块 | P95 ≤ 300 ms |
| NFR-LAT-003A | Avatar收到首个PCM到浏览器可播放首音频 | P95 ≤ 250 ms |
| NFR-LAT-004 | Avatar收到首个 PCM 到浏览器首个新视频帧 | P95 ≤ 500 ms |
| NFR-LAT-005 | 用户停顿到浏览器听到回复首音频 | P95 ≤ 1800 ms，P99 ≤ 2500 ms |
| NFR-LAT-006 | 用户打断到旧音频停止播放 | P95 ≤ 300 ms |
| NFR-LAT-007 | Gateway/Orc纯转发每跳处理开销 | P95 ≤ 20 ms，不含网络和排队 |
| NFR-LAT-008 | 原声直驱首个有效浏览器音频帧到首个对应数字人视频帧 | P95 ≤ 500 ms |
| NFR-LAT-009 | Voice Conversion收到首个有效输入帧到Avatar Worker收到首个变声PCM | P95 ≤ 250 ms |
| NFR-LAT-010 | Gateway接受`AVATAR_ACTION`到Worker返回action accepted/rejected | P95 ≤ 150 ms |
| NFR-LAT-011 | 已指定媒体时间戳的动作实际开始偏差 | P95 ≤ 80 ms；不得阻塞口型时间轴 |
| NFR-AVL-001 | 生产月度会话创建接口可用性 | ≥ 99.9% |
| NFR-AVL-002 | 单个模型实例异常后的新会话恢复 | ≤ 30秒 |
| NFR-DUR-001 | Session Directory实时绑定 | 故障时不得产生两个有效Owner；无法恢复的会话必须明确终止或重建，不能静默路由到错误Worker |

冷启动不计入稳态时延 SLO，但必须单独测量并报告。生产实例必须预热完成后才能进入 readiness。

`NFR-LAT-005`的默认预算由`500 + 400 + 300 + 300 + 250 = 1750 ms`构成，另留50 ms给Orc/Gateway处理；视频首帧`NFR-LAT-004`不计入“听到首音频”。各阶段P95不能简单相加推导整体P95，因此候选发布仍以同一trace实际测得的端到端P95为准。若目标硬件无法同时达到阶段和端到端目标，必须先优化或通过ADR连同产品影响一起修改，不能只放宽单项测试。

## 容量与背压要求

- NFR-CAP-001：每个服务必须声明 `max_concurrent_streams` 或等价容量，Scheduler 不得向已满实例分配新流。
- NFR-CAP-002：所有实时队列必须有界，并同时暴露队列深度与最老消息年龄。
- NFR-CAP-003：达到容量上限时必须快速返回 `RESOURCE_EXHAUSTED`，不得无限排队。
- NFR-CAP-004：视频发送积压时应该丢弃过期视频帧；不得通过无限队列维持表面完整性。
- NFR-CAP-005：控制事件不得因视频帧背压而被阻塞。
- NFR-CAP-006：动作按channel使用有界队列；低优先级动作达到容量时必须拒绝或替换，不能拖慢音频与口型。

## 安全与数据要求

- NFR-SEC-001：浏览器到 Gateway/Avatar 必须使用 TLS；WebRTC 媒体必须使用 DTLS-SRTP。
- NFR-SEC-002：生产内部服务必须使用 mTLS 或等价的工作负载身份认证。
- NFR-SEC-003：密钥不得进入源码、镜像层、日志或普通配置文件。
- NFR-SEC-004：日志默认不得记录原始 PCM、完整提示词、模型完整回复或视频帧；调试采样必须显式授权、限时并审计。
- NFR-SEC-005：Session Directory 仅保存路由恢复所需最小状态，不保存原始媒体。
- NFR-SEC-006：会话、日志和可选录制的留存时间必须可配置并按租户执行删除。
- NFR-SEC-007：系统必须在断网环境中完成构建制品导入、启动和运行；依赖、模型和镜像来源必须可追踪。
- NFR-SEC-008：租户配置、录制索引和审计元数据不得只保存在Valkey/Redis；生产录制必须使用可备份的关系库和对象存储。

## 兼容性与版本

- 内部 protobuf 包使用 `avastack.v1` 命名空间。
- 字段编号一经发布不得复用；删除字段必须标记 `reserved`。
- 新增可选字段属于向后兼容变更；改变字段语义、枚举含义或必需条件必须发布新版本。
- Gateway 外部 API 前缀固定为 `/api/v1`。
- 同一生产环境滚动升级时，连续相邻版本必须能够互操作。

## 待业务确认但不阻塞生成的参数

项目生成时先采用上述默认值，并在 `config/profiles/baseline.yaml` 集中保存。以下项目在生产冻结前必须确认：

1. 真实峰值并发和日均会话量。
2. 允许的端到端 P95/P99 时延。
3. 目标 GPU 型号、单机卡数和模型显存占用。
4. ASR、LLM、TTS、Avatar 的具体模型与许可证。
5. 角色数量、音色数量和视频分辨率档位。
6. 身份系统、租户模型、数据留存和审计要求。
7. Kubernetes、Valkey/Redis、关系库、对象存储、镜像仓库和证书基础设施版本。
8. 电话原媒体是否真的需要进入AI；若不需要，External Audio Bridge不进入首版。

## 规格追踪

- 接口如何落实功能需求，见[规格 08：服务接口](08-service-contracts.md)。
- 状态、打断和错误语义，见[规格 09：状态与错误](09-state-errors.md)。
- 每条要求如何验收，见[规格 11：验证与验收](11-verification-plan.md)。
- Windows、WSL2、Docker和Mock的唯一开发基线，见[规格 19](19-windows-wsl-dev.md)。
