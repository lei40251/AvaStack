# 规格 11：验证与验收计划

## 验收原则

项目完成不是“容器都启动”或“配置里写了模型名”，而是规格要求在可重复环境中产生证据。每次候选发布必须保存：版本、配置Profile、镜像digest、模型manifest、硬件、测试数据集、原始指标和结论。

## 测试层次

```mermaid
flowchart BT
    U["单元与状态机测试"] --> C["Proto/OpenAPI契约测试"]
    C --> M["Mock端到端闭环"]
    M --> R["真实模型集成"]
    R --> P["容量与时延"]
    P --> N["弱网与故障注入"]
    N --> S["安全与生产验收"]
```

下层失败时不得用上层“偶尔运行成功”替代。

## 必须自动化的测试

### 静态与契约

| 编号 | 场景 | 通过条件 |
| --- | --- | --- |
| TEST-CT-001 | OpenAPI/protobuf lint、生成和兼容性 | 无lint错误；相对基线无破坏性变更 |
| TEST-CT-002 | Scheduler Acquire/Renew/Release | SESSION/STREAM/TASK Scope、幂等、TTL、容量过滤、draining和重复释放符合规格；各Pipeline只申请最小资源，静音Session不占LLM/TTS任务槽 |
| TEST-CT-003 | Session Directory CAS | 并发更新只有一个成功；版本冲突明确返回 |
| TEST-CT-004 | ASR流 | 20 ms PCM输入，partial revision递增，仅一个final，取消停止输出 |
| TEST-CT-005 | LLM流 | delta sequence递增，finish唯一，首delta前可重试，取消后无有效旧事件 |
| TEST-CT-006 | TTS流 | PCM格式/长度正确，sequence连续，EOS唯一，取消整句有效 |
| TEST-CT-007 | Avatar接口 | 同一Session幂等创建并返回真实能力，旧generation音频被丢弃，关闭幂等 |
| TEST-CT-008 | 错误映射 | 业务错误、HTTP和gRPC状态与规格表一致 |
| TEST-CT-009 | 启动媒体选择 | aiortc/LiveKit分别通过同一契约；Profile和Provider注册表同一部署只能装配一个；Avatar Worker业务核心只接收统一接口且客户端不能选择 |
| TEST-CT-010 | 启动数字人选择 | Wav2Lip/Ditto分别通过同一契约；同一真实模型部署只能加载一个；`test`只允许Mock/CI；许可证策略生效 |
| TEST-CT-011 | 外部电话媒体许可（条件门禁） | 扩展启用时media_ticket随机、短期、绑定SIP Server/Call-ID且只能原子消费一次；未启用时相关能力不可用 |
| TEST-CT-012 | Service到Runtime适配 | ASR WebSocket、LLM HTTP/SSE、TTS/Voice Conversion/Avatar进程内映射的顺序、取消、deadline与错误符合规格 |
| TEST-CT-013 | 浏览器SSE事件 | 鉴权、事件类型、单调event_id、partial合并、终态不丢、`Last-Event-ID`窗口内重放和窗口外snapshot符合规格；两个媒体Profile一致 |
| TEST-CT-014 | 音频格式与重采样 | WebRTC输入按实际采样率解码并有状态转换为16 kHz PCM；按Pipeline交给ASR、Voice Conversion或本地特征；TTS/变声输出保持24 kHz；Session间无重采样器状态污染 |
| TEST-CT-015 | VAD与ASR STREAM | ASR输出唯一且有序的语音边界；普通静音不重新申请STREAM，媒体轨断开/重建时正确释放和重建 |
| TEST-CT-016 | 租约唯一Owner | SESSION创建时Owner即为选中的Orc；Gateway续租、错误mTLS身份或旧owner_epoch均被拒绝；ASR/LLM/TTS租约只由调用Orc续租，Voice Conversion STREAM只由持流Avatar Worker续租 |
| TEST-CT-017 | 配置Schema与Profile | `dev-wsl-mock`、`dev-wsl-livekit-mock`、`local-gpu-aiortc`、生产Profile全部通过；文档中的所有字段有Schema定义；未知字段、Mock进生产、矛盾功能组合均启动失败 |
| TEST-CT-018 | Session终止与物理删除 | 外部DELETE幂等进入TERMINATING/TERMINATED并保留墓碑；留存期前Purge被拒绝，合法Reaper凭据到期后才能物理删除 |
| TEST-CT-019 | 对话历史所有权 | LLM实例不保存权威历史；Orc故障时客户端收到明确事件且Session结束/重建，不从另一个Worker静默续接旧上下文 |
| TEST-CT-020 | PipelineSpec组合 | 四个模式字段缺失/未知、表外input/conversation/output组合、无文本来源却选择`TEXT_SEMANTIC/HYBRID`等情况在GPU分配前拒绝；五类基础组合创建后不可修改且只允许唯一驱动源；产品预设只是组合映射 |
| TEST-CT-021 | Voice Conversion契约 | Worker持有STREAM租约和双向Convert流；输入16 kHz、输出24 kHz、sequence/timebase连续；同一变声PCM驱动口型并发布；取消释放状态，失败不回退原声 |
| TEST-CT-022 | 文本驱动契约 | `TEXT_INPUT`只允许`input_mode=TEXT`；BYPASS只调用TTS，LLM_CHAT调用LLM/TTS，两者不创建ASR流且使用Turn/generation/取消语义 |
| TEST-CT-023 | 显式AvatarAction | 权限、角色能力、白名单、强度/时长、客户端禁止伪造source/系统priority和action_id幂等通过；支持动作返回accepted/completed，不支持返回明确rejected |
| TEST-CT-024 | 自动动作与仲裁 | 音频动作从最终播放PCM生成，文本动作从输入/回复语义生成；MANUAL/AUDIO_REACTIVE/TEXT_SEMANTIC/HYBRID开关正确；系统 > API > 文本 > 音频 > 空闲，按channel/媒体时间戳确定执行且口型不中断 |
| TEST-OPS-001 | 健康、就绪、摘流、指标与日志 | 每个服务的/livez、/readyz、/metrics和BeginDrain按规格10生效；模型Service的readiness验证真实Runtime预热；draining后不接新租约并完成已有流；结构化日志字段符合规格08且不含敏感字段 |
| TEST-ARC-001 | 全新项目边界 | 运行、构建和测试不导入现有项目代码、配置或资产路径 |

### Windows无GPU开发环境

| 编号 | 场景 | 通过条件 |
| --- | --- | --- |
| TEST-DEV-001 | Windows + WSL2 + Docker Desktop环境检查 | `make doctor`确认仓库位于WSL文件系统、Docker WSL Integration可用、端口无冲突且没有请求GPU；检查过程不修改宿主设置 |
| TEST-DEV-002 | `dev-wsl-mock`组件清单 | 仅启动WSL应用/Mock进程和Docker Valkey/Web；无CUDA、真实模型Runtime、LiveKit、Egress、TURN或外部媒体桥进程，运行期无公网模型API访问 |
| TEST-DEV-003 | Mock网络边界 | Gateway、Orc、ASR/LLM/TTS/Voice Conversion Mock和Test Avatar是独立进程，抓取连接或故障注入能证明它们使用正式REST/gRPC而非进程内调用 |
| TEST-DEV-004 | Windows浏览器本机媒体 | `make doctor-media`和Smoke测试从Windows浏览器经localhost建立ICE/DTLS/SRTP，收到可校验测试音视频并正常释放Session |
| TEST-DEV-005 | 开发生命周期安全 | `dev-mock`重复执行不产生重复进程；`dev-stop`可重入；`dev-reset`未设置`CONFIRM_DEV_RESET=1`时拒绝删除且绝不执行全局Docker prune |
| TEST-DEV-006 | `dev-wsl-livekit-mock`组件和权限 | 无GPU启动时只比默认Profile增加锁定版本的本机LiveKit Server和LiveKit MediaAdapter；没有aiortc、真实模型、Egress、TURN、SIP或External Audio Bridge；只有Gateway可读取LiveKit API secret，Avatar Worker仅持有短期Participant Token |

### Mock端到端

| 编号 | 场景 | 通过条件 |
| --- | --- | --- |
| TEST-E2E-000 | 无GPU启动完整Mock Profile | 一条标准命令启动；健康检查全绿；无公网访问 |
| TEST-E2E-001 | 创建Session并建立WebRTC | 浏览器收到音视频轨；Session进入ACTIVE并可关闭 |
| TEST-E2E-002 | 标准语音闭环 | 输入固定音频后依次出现ASR final、LLM delta、TTS PCM和Avatar帧 |
| TEST-E2E-003 | 用户打断 | generation只增加一次；300 ms内停止旧音频；迟到数据不播放 |
| TEST-E2E-004 | Gateway切换 | Gateway A创建后停止；Gateway B从Directory恢复并完成受支持的重连 |
| TEST-E2E-005 | 幂等和重复投递 | 重复创建、打断、关闭不产生双Session、双generation或租约泄漏 |
| TEST-E2E-006 | aiortc开发Profile | 一对一、无录制会话建立直连并完成标准闭环 |
| TEST-E2E-007 | LiveKit房间Profile | 两名用户与数字人加入同一房间；Avatar发布音视频；Egress完成测试录制 |
| TEST-E2E-008 | SIP系统 + External Audio Bridge（条件门禁） | 仅扩展纳入发布范围时执行；有效许可建立电话Participant，双向PCM/RTP、打断和挂断正确 |
| TEST-E2E-009 | 非法外部电话媒体接入（条件门禁） | 扩展启用时，无许可、过期、重放、错误SIP Server/Call-ID均不能加入Room或启动AI；扩展关闭时无监听端口 |
| TEST-E2E-010 | LiveKit多人角色 | controller语音驱动AI；viewer只能观看；经授权转移controller后旧音轨立即失去驱动权 |
| TEST-E2E-011 | 浏览器字幕与状态 | ASR partial/final、Turn/Session状态、错误和打断确认经SSE到达；重连后无重复终态且能恢复snapshot |
| TEST-E2E-012 | VAD和长静音 | 讲话、静音、再讲话产生正确Turn；静音期间不重复分配ASR，媒体轨关闭后租约释放 |
| TEST-E2E-013 | AEC双讲与回声 | 播放TTS且用户不讲话时不产生新用户Turn；用户插话时能识别并在300 ms目标内停止旧generation |
| TEST-E2E-014 | 本机LiveKit无GPU闭环 | Windows浏览器的controller和viewer、LiveKit Test Avatar Worker加入同一Room；只有controller驱动ASR，Avatar发布可校验音视频；关闭后Room、Participant、租约和进程回到基线，且未启动Egress |
| TEST-E2E-015 | 浏览器原声直驱 | 分别在aiortc和LiveKit Test Avatar Profile创建`LIVE_AUDIO + BYPASS + PASSTHROUGH + AUDIO_REACTIVE` Session；浏览器原声产生对应Avatar帧并作为下行音频返回，服务Trace和租约证明没有ASR/LLM/TTS/Voice Conversion调用、没有Turn/SSE字幕事件，也没有把PCM转发给Orc |
| TEST-E2E-016 | 浏览器变声驱动 | 两种媒体Profile都创建变声Pipeline；输出音色标记、PCM hash/sequence与Avatar帧证明口型和发布音频来自同一变声输出；只有Voice Conversion STREAM租约，无ASR/LLM/TTS调用；故障产生明确错误且不回退原声 |
| TEST-E2E-017 | 文本播报和AI文本对话 | `TEXT + BYPASS + TTS`与`TEXT + LLM_CHAT + TTS`都能输出同步音视频；前者不调用LLM，后者调用LLM，两者都无ASR租约并有正确Turn/SSE事件 |
| TEST-E2E-018 | 接口控制数字人动作 | 在原声、变声、文本和AI Pipeline分别提交允许/禁止/重复动作；动作结果经SSE返回，能力不足明确拒绝，重复action_id只执行一次 |
| TEST-E2E-019 | 声音/文本自动适配动作 | 确定性音频韵律和文本语义产生预期动作；与高优先级API动作冲突时按固定顺序仲裁，动作按媒体时间戳执行且口型、音频、视频连续 |

Mock必须支持可控延迟、错误、乱序和取消确认，不能只返回瞬时成功。Test Avatar必须提供确定性原声、变声、TTS和动作场景：把音频sequence/来源编码进输出帧标记，把动作channel/来源/仲裁结果写入测试元数据；Voice Conversion Mock输出可验证音色和timebase，令测试能够证明驱动源、资源调用和动作顺序。

`TEST-E2E-013`在无GPU CI中用确定性回声注入验证generation和误触发防护；候选发布还必须在支持的浏览器、麦克风、扬声器/耳机矩阵上做真实声学双讲测试并记录浏览器实际AEC设置。模拟测试不能替代真实声学验收。

### 真实模型集成

| 编号 | 场景 | 通过条件 |
| --- | --- | --- |
| TEST-AI-001 | ASR中文测试集 | 记录WER/CER、实时率、final延迟；达到项目冻结阈值 |
| TEST-AI-002 | LLM流式与上下文 | 首token、吞吐、8k上下文、停止词和取消符合适配契约 |
| TEST-AI-003 | TTS质量和格式 | 音色正确，无截断/爆音；输出精确满足24 kHz单声道契约 |
| TEST-AI-004 | Avatar同步与动作 | 原声、变声和TTS三种实际播放音频分别验证；音视频连续、变声口型同源，手工/文本/音频动作达到冻结质量且无持续帧龄增长 |
| TEST-AI-005 | 两小时长会话 | 无显存持续泄漏、线程/任务泄漏、队列无界增长 |
| TEST-AI-006 | 八小时Runtime稳态Soak | 固定并发和循环会话下无显存/内存持续增长、流失活、租约泄漏或错误率趋势恶化；这是候选模型/Runtime门禁，不要求单个Session连续八小时 |

模型质量阈值依赖具体模型和业务数据，必须在选型ADR中冻结。未冻结前测试可以报告数值，但不能声称质量验收完成。

## 性能验收

### 方法

- 使用[规格 07](07-requirements-slo.md)的生产基线Profile：100在线、30活跃生成。
- 先完成30分钟预热，再连续测试60分钟；另做2小时稳定性测试。
- 客户端与服务端时间采用NTP/PTP同步或使用服务端trace阶段时间避免时钟误差。
- 每种模型实例数、GPU型号、批处理策略必须记录。
- 同时报P50、P95、P99、错误率和样本数；只报平均值不通过。

| 编号 | 指标 | 门槛 |
| --- | --- | --- |
| TEST-PERF-001 | ASR final | P95≤500 ms |
| TEST-PERF-002 | LLM首token | P95≤400 ms |
| TEST-PERF-002A | 首token到首个可合成分句提交 | P95≤300 ms |
| TEST-PERF-003 | TTS首PCM | P95≤300 ms |
| TEST-PERF-003A | Avatar首PCM到浏览器可播放首音频 | P95≤250 ms |
| TEST-PERF-004 | Avatar输入到浏览器新视频帧 | P95≤500 ms；不计入首音频加和 |
| TEST-PERF-005 | 用户停顿到端到端回复首音 | P95≤1800 ms、P99≤2500 ms；必须使用同一trace实测，不能用阶段P95相加冒充 |
| TEST-PERF-006 | 打断停止旧音频 | P95≤300 ms |
| TEST-PERF-007 | 60分钟容量稳态 | 成功率≥99.9%，队列帧龄和内存无持续上升趋势 |
| TEST-PERF-008 | Voice Conversion首个输出PCM | P95≤250 ms；连续流无缓冲增长 |
| TEST-PERF-009 | AvatarAction确认与开始偏差 | ack P95≤150 ms；定时动作开始偏差P95≤80 ms |

如果模型选型无法满足默认门槛，应先调整模型、批处理、分句和容量，再通过ADR修改SLO；不得仅放宽告警阈值。

## 弱网验收

候选发布分别用aiortc和LiveKit Profile测试浏览器链路；只有External Audio Bridge进入发布范围时，才对其RTP链路施加网络条件。两个Profile分开启动，不在同一部署同时测试，不把内部gRPC弱网与外部媒体弱网混为一类。

| 编号 | 网络条件 | 通过条件 |
| --- | --- | --- |
| TEST-NET-001 | RTT 100 ms、随机丢包2%、jitter 30 ms，10分钟 | 会话不断开；音频可理解；视频可降级且延迟不持续累积 |
| TEST-NET-002 | RTT 200 ms、随机丢包5%、jitter 50 ms，5分钟 | 不出现无限队列；恢复正常网络后30秒内回到稳定质量 |
| TEST-NET-003 | UDP完全阻断 | 在配置允许时通过TURN TCP/TLS建立连接，或返回可诊断错误 |
| TEST-NET-004 | 路径切换/短时断网10秒 | 触发ICE restart或重建；在30秒宽限内恢复或明确终止 |
| TEST-NET-005 | 带宽从5 Mbps降至800 kbps再恢复 | 码率/画质自适应；不得被2 Mbps硬下限阻止降级 |

保存WebRTC统计：RTT、jitter、packetsLost、NACK、PLI、可用出站码率、实际码率、FPS和发送帧龄。

启用External Audio Bridge时额外保存：SIP Server身份、许可ID哈希、媒体适配器、RTP丢包和jitter或PCM sequence、编解码器、重采样耗时、DTMF/挂断事件、Participant加入/离开时间；日志不得记录原始许可值。

## 多实例与故障注入

| 编号 | 故障 | 通过条件 |
| --- | --- | --- |
| TEST-HA-001 | 各服务至少2副本，连续创建100个Session | 分配符合容量；ASR/Orc/Avatar的流不跨实例漂移 |
| TEST-HA-002 | 随机终止一个ASR/LLM/TTS/Voice Conversion实例 | 新请求30秒内避开故障实例；按重试矩阵处理在途请求；变声不静默回退原声 |
| TEST-HA-003 | Avatar Worker被终止 | 受影响Session明确重建或失败；其他Worker会话不受影响；租约回收 |
| TEST-HA-004 | Orc实例被终止 | 只影响其持有会话；新会话正常；状态无永久悬挂 |
| TEST-HA-005 | Gateway实例被终止 | 已建立的直连媒体按设计继续或重连；新Gateway可查Session |
| TEST-HA-006 | Redis主节点故障切换 | 禁止状态静默回退；恢复后无重复活跃租约 |
| TEST-HA-007 | Worker优雅摘流 | 不接新Session；旧流在宽限内结束；升级后ready再分配 |
| TEST-HA-008 | SESSION创建期间终止Gateway/Orc | Gateway故障不影响已启动Orc续租；StartSession前故障的租约由显式释放或TTL回收；Orc故障不会产生第二续租者或错误Owner |

## 安全和私有化验收

| 编号 | 检查 | 通过条件 |
| --- | --- | --- |
| TEST-SEC-001 | 未认证、跨租户和越权请求 | 全部拒绝，产生审计事件，不泄露资源存在性 |
| TEST-SEC-002 | Secret扫描和日志检查 | 源码、镜像层、配置、日志无凭据和原始媒体 |
| TEST-SEC-003 | mTLS身份 | 未授权工作负载无法调用内部RPC；轮换后连接恢复 |
| TEST-SEC-004 | 网络策略 | 实际连通关系与规格矩阵一致；默认公网出口不可用 |
| TEST-SEC-005 | 离线安装 | 在无互联网环境从签名制品完成安装、启动和Mock验收 |
| TEST-SEC-006 | SBOM/许可证/模型清单 | 每个发布版本可追溯且经审批，无未知制品 |
| TEST-SEC-007 | 删除与留存 | 到期Session和配置的数据按策略删除，审计记录符合要求 |
| TEST-SEC-008 | 电话两层准入（条件门禁） | 仅扩展启用时执行；SIP终端身份和Gateway业务许可分别验证，绕过任一层不能获得AI媒体服务 |
| TEST-SEC-009 | Runtime端口隔离 | ASR/LLM/TTS/Voice Conversion Runtime仅适配层可访问；没有Ingress、NodePort、LoadBalancer或集群普通Service |
| TEST-SEC-010 | 持久数据和对象存储 | 录制索引、审计和对象均按租户授权、加密、留存与删除；Valkey/Redis不是唯一副本 |
| TEST-SEC-011 | Room最小权限 | Token绑定Room、identity、角色和短TTL；viewer不能发布驱动轨或订阅无权轨道，跨租户identity被拒绝 |
| TEST-SEC-012 | Directory最小状态 | SessionRecord与实时Redis key schema不含PCM、对话全文、原始媒体或敏感令牌；实时库只存Binding、租约、幂等键和公开状态 |
| TEST-DR-001 | PostgreSQL/对象存储备份恢复 | 在冻结RPO/RTO内恢复，并能通过录制索引定位对象 |
| TEST-DR-002 | Valkey/Redis故障恢复 | 不出现双Owner或错误Worker路由；不可恢复Session被明确终止/重建 |

正式安全评审还应包含威胁建模、依赖漏洞处置和渗透测试；本规格不替代组织安全流程。

## CI/CD门禁

### 每次提交

- 格式、静态检查、单元测试。
- protobuf/OpenAPI lint和breaking检查。
- TEST-CT核心集合（001–009、013–024，以及010/011的配置门禁部分）与TEST-OPS-001；TEST-CT-010/012的真实模型部分和TEST-CT-011仅在条件扩展或候选发布时执行。
- Mock制品构建、TEST-DEV全部测试以及TEST-E2E-000至006、011至019。
- Secret和依赖扫描。

### 候选发布

- 真实模型TEST-AI。
- TEST-PERF、TEST-NET、TEST-HA和TEST-SEC。
- 镜像签名、SBOM、模型manifest和离线安装包。
- 升级、摘流、回滚、Valkey/Redis、PostgreSQL和对象存储备份恢复演练。

## 发布阻断条件

任一情况存在时不得标记生产就绪：

- MUST需求没有对应测试或测试失败。
- 模型只在配置中声明，未通过ready warm-up和真实推理验证。
- 端到端时延只给平均值或没有原始trace证据。
- 弱网下通过扩大队列导致延迟持续积累。
- 打断后仍可能播放旧generation音频。
- 变声前音频驱动口型而播放变声后音频，或变声失败静默回退原声。
- 显式/文本/音频动作绕过能力校验、没有幂等终态或仲裁结果不确定。
- 多实例下Avatar/Orc会话会随机漂移。
- Secret、模型许可证、SBOM或离线制品来源不清楚。
- 回滚和数据恢复没有演练。

## 验收报告模板

每次候选发布必须生成：

```text
release_id / git_commit / image_digests
config_profile / model_manifest / hardware_manifest
test_suite_version / dataset_version
requirement_id -> test_id -> result -> evidence_uri
SLO表(P50/P95/P99/错误率/样本数)
已知限制 / 风险接受人 / 到期日
发布、回滚和恢复结论
```

新项目如何生成这些测试与目录，见[规格 12：项目生成蓝图](12-generation-blueprint.md)。
