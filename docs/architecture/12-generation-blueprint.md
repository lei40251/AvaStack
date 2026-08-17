# 规格 12：新项目生成蓝图

## 生成目标

本页定义从规格生成一个全新的 `xavatar-next` 项目时必须得到的仓库、可运行闭环和完成标准。默认采用一个Monorepo管理协议、服务、部署和测试；每个服务仍可独立构建和发布。

## 技术基线

为减少首版语言和工具分裂，默认选择：

| 区域 | 默认技术 | 约束 |
| --- | --- | --- |
| Gateway/Orc/Scheduler/Directory | Python 3.12、uv、asyncio、gRPC AsyncIO、FastAPI | 同一结构化日志、配置和遥测库；不再保留框架二选一 |
| 模型Service适配层 | Python + gRPC AsyncIO | 控制接口一致；Python/CUDA版本按模型Runtime兼容矩阵分别锁定，不强迫全部使用3.12 |
| 浏览器 | TypeScript、Vite | WebRTC、会话状态和统计采集独立模块 |
| API | protobuf v3、OpenAPI 3.1 | 生成代码，不手写重复DTO |
| 实时状态 | Valkey/Redis | 通过Session Directory和Scheduler封装，只存Binding、租约和幂等键 |
| 持久数据 | PostgreSQL或企业关系库 + S3兼容对象存储 | 录制索引、审计、租户配置和大对象不进入实时Redis |
| 无GPU个人开发 | Windows + WSL2进程监督器 + Docker Compose基础设施 | 默认`dev-wsl-mock`，可选`dev-wsl-livekit-mock`验证Room；均不安装CUDA和真实模型 |
| GPU集成开发 | Docker Compose/目标GPU服务器 | `local-gpu`；模型镜像按硬件锁定 |
| 生产部署 | Kubernetes + Helm | 冻结一种模板来源，不再同时生成Kustomize |
| 观测 | OpenTelemetry、Prometheus兼容指标 | trace_id贯穿全链路 |
| 测试 | pytest、协议契约测试、浏览器E2E | 必须支持无GPU CI |

具体框架版本在生成时锁定到经过验证的版本，并记录ADR。若团队选择Go实现控制面，也可以调整，但必须保持规格中的API和行为不变。

## 仓库结构

```text
xavatar-next/                                      # 新一代XAvatar Monorepo根目录
├── README.md                                      # 项目入口、开发命令、架构链接和运维边界
├── Makefile                                       # API生成、测试、构建、启动和发布的稳定命令入口
├── pyproject.toml                                 # 控制面Python workspace、工具和测试公共配置
├── uv.lock                                        # 控制面Python依赖的可复现锁文件
├── api/                                           # 所有跨进程公共API的唯一源目录
│   ├── buf.yaml                                   # protobuf模块、lint和breaking基线配置
│   ├── buf.gen.yaml                               # Python gRPC代码生成配置
│   ├── openapi/                                   # Gateway对外HTTP契约目录
│   │   └── gateway-v1.yaml                        # /api/v1 REST与SSE OpenAPI 3.1契约
│   └── proto/                                     # 集群内部gRPC protobuf源目录
│       └── xavatar/                               # 项目protobuf命名空间
│           └── v1/                                # v1接口版本目录
│               ├── common.proto                   # PipelineSpec、RequestContext、AudioChunk和AvatarAction
│               ├── scheduler.proto                # SESSION/STREAM/TASK分配、租约和实例注册
│               ├── session_directory.proto        # SessionRecord、CAS、查询和终止接口
│               ├── orchestrator.proto             # 会话启动、事件、打断和停止接口
│               ├── asr.proto                      # 双向PCM识别流和partial/final事件
│               ├── llm.proto                      # 流式生成、usage、finish和取消接口
│               ├── tts.proto                      # 分句合成、流式PCM和取消接口
│               ├── voice_conversion.proto         # 双向变声PCM流、profile、状态和取消接口
│               └── avatar.proto                   # Avatar Worker会话、驱动、动作、媒体描述和关闭接口
├── generated/                                     # 由API工具生成且禁止手工编辑的代码
│   └── python/                                    # 内部gRPC Python客户端与服务端桩
├── services/                                      # 项目自有的可独立构建部署单元
│   ├── gateway/                                   # 身份、租户授权、Session REST和媒体凭据
│   ├── orchestrator/                              # Turn/generation、Action Planner、取消和模型编排
│   ├── resource_scheduler/                        # 容量注册、Scope分配、租约和draining
│   ├── session_directory/                         # Valkey/Redis上的Session CAS和稳定Binding
│   ├── asr_service/                               # 项目ASR gRPC到FunASR原生协议适配
│   ├── llm_service/                               # 项目LLM gRPC到vLLM/SGLang HTTP+SSE适配
│   ├── tts_service/                               # 进程内CosyVoice Python流式推理及项目TTS gRPC边界
│   ├── voice_conversion_service/                  # 流式变声模型适配及双向gRPC边界
│   └── avatar_worker/                             # 数字人引擎、特征、渲染、编码和唯一MediaAdapter
├── runtimes/                                      # 第三方Runtime启动封装；不提交完整源码或权重
│   ├── asr/                                       # FunASR sidecar镜像、启动和localhost:10095健康检查
│   └── llm/                                       # vLLM/SGLang sidecar镜像、启动和localhost:8000健康检查
├── libs/                                          # 不含业务状态机的项目共享库
│   └── python/                                    # Python公共包工作区
│       └── xavatar_common/                        # 所有服务复用的基础库
│           ├── config/                            # 强类型配置、Profile合并和未知键校验
│           ├── errors/                            # 业务错误与HTTP/gRPC状态映射
│           ├── grpc/                              # client/server、deadline、拦截器和mTLS
│           ├── ids/                               # UUIDv7、幂等键和generation辅助方法
│           ├── observability/                     # 结构化日志、指标、Trace和敏感字段过滤
│           └── storage/                           # Valkey、PostgreSQL和对象存储客户端基础封装
├── web/                                           # 浏览器端TypeScript/Vite客户端
│   ├── package.json                               # Web依赖和脚本声明
│   ├── package-lock.json                          # Web依赖锁文件；固定npm，不再保留包管理器二选一
│   └── src/                                       # Web业务源代码
│       ├── generated/                             # 由OpenAPI生成的Gateway客户端，禁止手工编辑
│       ├── events/                                # SSE重连、event_id、snapshot和字幕状态归并
│       └── media/                                 # getUserMedia AEC约束、WebRTC和实际设置上报
├── mocks/                                         # 无GPU CI和故障注入使用的协议兼容实现
│   ├── scripted_asr/                              # 可控partial/final、延迟、乱序和错误的ASR Mock
│   ├── scripted_llm/                              # 可控token、取消和错误的LLM Mock
│   ├── tone_tts/                                  # 输出确定性PCM和故障场景的TTS Mock
│   ├── scripted_voice_conversion/                 # 可验证音色/timebase及故障的流式变声Mock
│   ├── test_avatar/                               # 输出测试图案、音频和动作事件的Avatar Mock
│   ├── dev_oidc/                                  # 签发本机短期JWT和越权场景的身份Mock
│   └── scenarios/                                 # 版本化延迟、错误、取消和乱序场景YAML
├── storage/                                       # 持久化结构和生命周期规范
│   ├── postgres/                                  # 租户、角色、审计和录制索引数据库资产
│   │   └── migrations/                            # 只前进、可回滚演练的版本化SQL迁移
│   ├── realtime/                                  # Valkey/Redis key、TTL、CAS和故障语义文档
│   │   └── keyspace.md                            # Key命名、所有者、TTL和敏感字段限制
│   └── object_store/                              # 录制、角色素材和离线产物规则
│       └── lifecycle.yaml                         # 加密、保留、归档和删除生命周期基线
├── config/                                        # 非Secret的强类型配置源目录
│   ├── schema.json                                # 所有Profile共用的机器可验证配置Schema
│   ├── base.yaml                                  # 协议、超时、音频和默认安全基线
│   └── profiles/                                  # 启动时只选择一个的部署Profile
│       ├── dev-wsl-mock.yaml                      # Windows/WSL2无GPU完整Mock闭环
│       ├── dev-wsl-livekit-mock.yaml              # 同机LiveKit Room + Test Avatar无GPU集成闭环
│       ├── dev-wsl-mock-turn.yaml                 # 本机网络必须中继时的显式coturn覆盖
│       ├── local-gpu-aiortc.yaml                  # 单机真实模型和aiortc集成Profile
│       └── prod-livekit.yaml                      # LiveKit多人/录制生产Profile
├── deploy/                                        # 部署模板和基础设施配置
│   ├── compose/                                   # dev-wsl-mock基础设施及本地GPU开发编排
│   ├── helm/                                      # 唯一Kubernetes生产Chart及values
│   ├── livekit/                                   # LiveKit Server、TURN和Egress配置
│   │   └── local-dev.template.yaml                # 生成.gitignore内本机LiveKit配置的无Secret模板
│   └── observability/                             # OTel Collector、看板和告警规则
├── tests/                                         # 跨服务自动化验收套件
│   ├── unit/                                      # 领域逻辑、状态机和边界条件测试
│   ├── contract/                                  # OpenAPI/protobuf及Mock/真实实现一致性测试
│   ├── e2e/                                       # 浏览器、模型链和Profile端到端测试
│   ├── performance/                               # 首包、吞吐、容量和长稳测试
│   ├── network/                                   # 丢包、抖动、限带宽、TURN和ICE恢复测试
│   ├── fault/                                     # Pod/Runtime/存储故障与draining测试
│   ├── security/                                  # 身份、跨租户、Secret、NetworkPolicy和制品测试
│   └── disaster_recovery/                         # 数据备份恢复与RPO/RTO演练
├── tools/                                         # 可重复、非交互的工程和发布工具
│   ├── generate_api/                              # 生成并检查OpenAPI/protobuf代码
│   ├── verify_offline_bundle/                     # 断网制品、签名、校验和与依赖完整性验证
│   ├── collect_release_evidence/                  # 汇总测试、SLO、manifest和风险接受证据
│   ├── validate_traceability/                     # 检查Requirement到Evidence没有断链
│   └── devctl/                                    # WSL应用/可选LiveKit进程监督、Provider选择、PID、ready和安全reset
├── docs/                                          # 新项目自己的长期维护文档
│   ├── architecture/                              # 已冻结架构规格副本和版本来源
│   ├── adr/                                       # 模型、平台、安全和例外决策记录
│   ├── runbooks/                                  # 安装、升级、回滚、故障和恢复操作手册
│   └── requirements-traceability.md               # Requirement→Contract→Code→Test→Evidence矩阵
└── .github/                                       # 使用GitHub时的CI与仓库策略；内部平台可等价替换
    └── workflows/                                 # API、测试、镜像、扫描和发布流水线
```

上树是首版必须生成的仓库边界。后续新增的每个目录和文件也必须在其父目录`README.md`或本树的维护版中说明用途、Owner、是否生成以及能否进入发布制品，禁止重新出现职责不明的`utils/`、`misc/`或重复媒体服务。

只有D-019确认电话原媒体必须进入AI并完成PCM/RTP对接PoC后，才追加以下可选项：

```text
api/proto/xavatar/v1/external_audio.proto          # 可选电话授权、媒体许可和Bridge控制契约
extensions/                                       # 不进入默认核心Profile的扩展根目录
└── external_audio_bridge/                         # PCM/RTP与LiveKit Participant之间的可选转换服务
config/profiles/prod-livekit-external-audio.yaml   # 显式启用Bridge的生产Profile覆盖
```

## 生成顺序

### 里程碑M0：冻结契约

交付：

- 规格07–12和16–19复制进新项目并记录来源版本。
- protobuf、OpenAPI和错误码清单。
- `PipelineSpec`四组枚举、允许组合表，以及REST、SessionRecord、StartSession和CreateAvatarSession之间的不可变字段映射。
- `AvatarAction`统一消息、角色能力集合、来源/优先级规则、动作状态机和Voice Conversion双向流契约。
- 接口生成命令和breaking-change基线。
- ADR-001技术栈、ADR-002启动MediaAdapter、ADR-003 Helm交付方式、ADR-004启动AvatarEngine与许可证策略；只有电话原媒体确认进入AI时才创建ADR-005 External Audio Bridge。

完成条件：TEST-CT-001通过，生成的Python/TypeScript代码可导入；此阶段不实现真实模型。

### 里程碑M1：无GPU Mock闭环

实现最小但真实的服务进程：

- Gateway完成创建、协商、查询、事件和关闭API。
- Static Scheduler返回固定Mock端点和租约。
- Directory写Redis并支持CAS。
- Orc实现Turn/generation/取消状态机。
- Scripted ASR按测试音频输出语音边界、partial/final。
- Scripted LLM按时间输出token。
- Tone TTS输出格式正确的测试PCM。
- Scripted Voice Conversion输出可验证音色、连续timebase和可注入失败的24 kHz PCM。
- Test Avatar生成可识别的视频帧和音频，并建立WebRTC。
- Test Avatar覆盖原声、变声和TTS三种唯一驱动源，并把最终音频sequence/来源编码进帧元数据；变声使用同一输出PCM驱动口型和回发。
- Gateway/Orc/Test Avatar实现`TEXT_INPUT`、显式`AVATAR_ACTION`、文本语义动作、音频反应动作和确定性分channel仲裁。
- Avatar Worker的MediaAdapter提供相同契约测试替身；开发默认只启动aiortc，测试LiveKit时使用单独Profile重启。业务Worker只接收注入的统一接口，Provider注册表和部署组合根负责装配，不编写`if media_backend == ...`请求路径分支。

完成条件：规格11定义的核心TEST-CT、TEST-OPS-001、TEST-DEV全部以及TEST-E2E-000至006、011至019通过；条件扩展未启用时必须证明没有对应进程和端口。此时已经能验证架构，而不是等模型接入后才发现接口问题。

### 里程碑M2：逐个接入真实模型

按ASR → LLM → TTS → Voice Conversion → Avatar顺序替换Mock，每次只替换一个Service：

1. 先保持另外四个Mock，运行该Service契约和真实模型测试。
2. 验证采样率、流式首包、取消、显存和预热。
3. ASR验证WebSocket映射，LLM验证HTTP/SSE映射，TTS验证进程内Python流式推理，Voice Conversion验证连续状态/timebase/取消，Avatar验证进程内帧路径和冻结动作清单。
4. 通过后将Service和Runtime组合加入`local-gpu-aiortc` Profile。
5. 保留Mock作为CI和故障注入基线。

完成条件：TEST-AI-001至006通过，模型、权重、许可证和硬件manifest冻结。

### 里程碑M3：多实例和生产能力

- 实现Dynamic Scheduler、实例注册、容量评分、租约和draining。
- 生成Kubernetes资源、NetworkPolicy、mTLS、Redis HA和TURN配置。
- 为多人/录制Profile部署自托管LiveKit、Egress、PostgreSQL索引和对象存储；只有电话扩展冻结后才部署External Audio Bridge并实现一次性媒体许可。
- 部署至少两个控制面副本并对各Worker做针对性多副本测试。
- 接入指标、trace、告警和runbook。

完成条件：TEST-PERF、TEST-NET、TEST-HA、TEST-SEC达到门槛。

### 里程碑M4：离线发布

- 生成签名镜像清单、SBOM、模型/资产manifest。
- 制作离线bundle和校验工具。
- 从空白、断网环境安装并执行Mock smoke和真实模型ready检查。
- 演练升级、摘流、回滚、备份恢复。

完成条件：候选发布报告完整且没有[规格 11](11-verification-plan.md)中的阻断项。

## 标准开发命令契约

项目固定使用Make作为面向开发、CI和交付文档的稳定入口；Make内部可以调用uv、npm、buf、Docker或Helm，但调用方不依赖这些脚本的目录细节：

```text
make api-lint          # API格式和兼容性
make api-generate      # 生成客户端/服务端代码
make test-unit
make test-contract
make doctor            # 只读检查Windows/WSL/Docker、端口和资源
make doctor-media       # 只读验证Windows浏览器到当前WSL媒体后端的ICE/DTLS/SRTP路径
make bootstrap-dev     # 准备锁定依赖和本地开发配置
make dev-mock          # WSL进程 + Compose基础设施启动无GPU完整闭环
make dev-livekit-mock  # 互斥启动本机LiveKit + 同一套无GPU Mock服务
make dev-status
make test-smoke        # 登录、建Session、WebRTC和标准对话闭环
make test-pipelines    # 原声、变声、文本、AI语音/文本组合及资源断言
make test-actions      # 显式、文本、音频动作能力与仲裁
make test-livekit-smoke # Room角色、Avatar Participant和媒体轨闭环
make dev-stop
make test-e2e
make dev-logs          # 聚合并脱敏本地日志
make dev-reset         # 需CONFIRM_DEV_RESET=1的项目范围安全重置
make dev-local-gpu     # 启动单副本真实模型
make build-images
make test-performance
make test-network
make test-fault
make release-evidence
make offline-bundle
```

每个命令必须非交互、失败返回非零状态，并能在README中找到输入、输出和前置条件。

## 服务实现模板

每个服务目录必须包含：

```text
README.md              # 职责、API、依赖、运行、Owner和故障行为
pyproject.toml         # 该服务Python版本、包信息和直接依赖
uv.lock                # 该服务/兼容环境的可复现依赖锁；模型服务不得共用不兼容锁
src/                   # 业务实现和明确命名的Python包
tests/                 # 单元和本服务契约测试
Dockerfile             # 多阶段、非root、无运行时公网下载
```

控制面服务可以加入根uv workspace并共享根`uv.lock`；TTS和Avatar等模型进程必须按已验证的Python/CUDA依赖拥有独立锁文件和镜像。配置Schema在根`config/schema.json`统一生成，服务只声明自己消费的配置段，禁止复制多份逐渐漂移的Schema。live/ready/drain实现在`src/`内并由统一公共库注册，不创建含义不明的`health.*`占位文件。

共同规则：

- 构造函数或应用工厂注入客户端、时钟和ID生成器，便于确定性测试。
- 网络边界使用生成类型，内部领域对象不直接泄露proto实现细节。
- 所有后台Task必须有owner、取消路径和shutdown等待。
- 所有队列创建时声明容量和满载行为。
- 不在请求路径加载模型、下载权重或新建昂贵连接。
- Gateway和Orc不得加载任何模型。ASR/LLM Service默认调用同Pod localhost Runtime；TTS和Voice Conversion Service分别封装冻结模型Runtime；Avatar Worker进程内集成选定AvatarEngine并拥有唯一MediaAdapter。Action Planner只输出受限`AvatarAction`，不加载模型或直接操作引擎。
- Mock与真实Worker是不同实现，但使用同一服务接口和契约套件。

## 第一批任务切分

| 工作包 | 可写范围 | 验收 |
| --- | --- | --- |
| WP-01 API | `api/`、`generated/` | TEST-CT-001 |
| WP-02公共库 | `libs/python/` | 配置、错误、ID、trace单元测试；TEST-CT-017配置Schema校验 |
| WP-03状态服务 | Scheduler、Directory | TEST-CT-002/003/016 |
| WP-04编排 | Orc | Turn、generation、VAD边界、Action Planner、SSE源事件和取消状态机 |
| WP-05模型Mock | `mocks/`和Worker壳 | TEST-CT-004至007、014、015、020至024；TEST-CT-012的Service到Runtime映射随M2真实适配层执行 |
| WP-06 Gateway/Web | Gateway、`web/` | TEST-CT-008、013和WebRTC建链 |
| WP-07集成部署 | WSL进程监督器、本机LiveKit、Compose基础设施、E2E | TEST-DEV、TEST-E2E-000至006、011至019；TEST-CT-009/010的启动选择门禁 |

WP-01先完成；WP-02随后稳定公共规则。WP-03至06在接口冻结后可以并行，WP-07负责集成，不应通过修改接口来掩盖服务实现不一致。

## 需求追踪矩阵

`docs/requirements-traceability.md` 必须机器可检查地维护：

```text
Requirement -> API/State -> Implementation -> Test -> Evidence
FR-008 -> generation/Interrupt -> orchestrator/avatar -> TEST-E2E-003 -> artifact URI
```

每个MUST要求必须至少有一个测试；每个公开API必须能追溯到需求或运维目的；孤立接口不得进入v1。

## 新项目完成定义

只有同时满足以下条件，才可以说“已根据规格生成新项目”：

- 仓库结构、API生成、强类型配置和所有服务进程存在。
- `dev-wsl-mock` Profile在指定Windows/WSL2开发环境中用一条标准命令启动并通过完整端到端测试。
- `dev-wsl-livekit-mock`在同一无GPU环境验证Room、Token、controller/viewer和Avatar Participant路径，且未启动Egress或真实模型。
- Session、Turn、generation、租约和错误语义实现并测试。
- 原声、变声、文本播报、AI语音和AI文本Pipeline均通过同一创建/媒体契约；资源Trace证明各组合只调用需要的模型，驱动源和`PipelineSpec`在Session内不可切换。
- 显式API、文本语义、音频反应和空闲动作均通过统一`AvatarAction`、能力协商、幂等状态和确定性仲裁；口型使用最终发布PCM并独立连续推进。
- 开发切换到真实Worker不修改Gateway/Orc业务代码。
- 多实例不会破坏Orc、ASR和Avatar的会话粘性。
- aiortc和LiveKit分别实现同一Worker内部MediaAdapter契约，启动时由Provider注册表和部署组合根只注入一个，业务状态机不含媒体后端条件分支；LiveKit实现内置客户端，aiortc实现持有PeerConnection。
- Test Engine、Wav2Lip和Ditto分别实现同一Avatar接口；`test`只允许Mock/CI，真实Profile启动时只加载Wav2Lip或Ditto一个，未选模型不占显存。
- 真实模型经过推理、预热、取消和容量验证，不能只凭配置声明。
- 性能、弱网、故障、安全和离线部署证据达到冻结门槛。
- README、ADR、runbook、制品清单、回滚和验收报告齐全。

## 开始生成前的输入清单

生成M0/M1只需要确认仓库名和代码托管；仓库名已确认为`xavatar-next`（新建独立仓库），代码托管仍需确认；开发机已经冻结为[规格19](19-windows-wsl-dev.md)定义的Windows + WSL2 + Docker无GPU环境。进入M2/M3前必须提供：

- ASR、LLM、TTS、Voice Conversion、Avatar五类真实模型及版本/许可证；Voice Conversion模型未冻结时不得宣称变声生产就绪。
- Ditto/所选Avatar引擎可支持的gesture、expression、gaze、posture动作白名单、参数范围和角色资产能力。
- GPU和节点规格。
- 身份认证和证书体系。
- Redis/Kubernetes/镜像仓库环境。
- 生产并发、SLO、留存和审计最终值。
- PostgreSQL或企业关系库、S3兼容对象存储和备份恢复目标。
- 电话原媒体是否进入AI；默认不生成External Audio Bridge。

若这些输入尚未确定，可以先完成M0和M1；不要用未经确认的模型或基础设施假装完成生产交付。
