# 规格 09：状态机、打断与错误处理

## 状态所有权

状态必须有唯一权威所有者：

| 状态 | 权威所有者 | 持久化位置 |
| --- | --- | --- |
| 会话路由、稳定Binding和公开状态 | Session Directory | Valkey/Redis |
| Session的不可变`PipelineSpec` | Session Directory | 与SessionRecord一起保存；所有服务只读使用 |
| 当前Turn、generation、模型调用和取消树 | Orchestrator | Orc内存；最小检查点写Directory |
| WebRTC、变声流、渲染、编码、播放游标和动作仲裁 | Avatar Worker | Worker内存；动作结果回传Orc/Gateway |
| 实例容量与SESSION/STREAM/TASK租约 | Resource Scheduler | Scheduler存储/Valkey/Redis |
| 对话历史 | Orchestrator | 首版只存Session内存；不生成Conversation Store，不持久化完整对话 |
| 租户/角色配置、审计和录制索引 | Gateway控制面 | PostgreSQL或现有企业关系库；dev-wsl-mock使用内存种子实现同一仓储接口 |
| 录制与角色大对象 | Egress/资产服务 | 内网S3兼容对象存储 |

不得让 Gateway 进程内字典成为生产会话的唯一来源。

## Session状态机

```mermaid
stateDiagram-v2
    [*] --> ALLOCATING
    ALLOCATING --> ALLOCATED: 资源绑定成功
    ALLOCATING --> FAILED: 分配失败/超时
    ALLOCATED --> CONNECTING: 开始WebRTC协商
    CONNECTING --> ACTIVE: 媒体和Orc就绪
    CONNECTING --> RECONNECTING: 临时断线
    ACTIVE --> RECONNECTING: PeerConnection失效
    RECONNECTING --> ACTIVE: 宽限期内恢复
    RECONNECTING --> TERMINATING: 超过重连宽限
    ALLOCATED --> TERMINATING: 用户关闭/创建超时
    ACTIVE --> TERMINATING: 用户关闭/致命错误/空闲超时
    FAILED --> TERMINATING: 清理已分配资源
    TERMINATING --> TERMINATED: 资源释放完成或到达清理期限
    TERMINATED --> [*]
```

约束：

- ST-SES-001：状态转换必须使用 Session Directory CAS版本更新。
- ST-SES-002：`TERMINATED` 是终态；任何旧事件不得恢复会话。
- ST-SES-003：`ALLOCATING` 默认10秒超时，`CONNECTING` 默认30秒超时。
- ST-SES-004：`RECONNECTING` 默认30秒宽限；期间保留原 Avatar binding。
- ST-SES-005：进入 `TERMINATING` 后，按 Orc、Avatar、Scheduler 的顺序发起取消/关闭/释放；每步均幂等。
- ST-SES-006：清理失败不得让会话永久停在 `TERMINATING`；后台Reaper重试，租约TTL做最终兜底。
- ST-SES-007：外部DELETE只触发CAS进入`TERMINATING`；清理完成后的`TERMINATED`记录作为墓碑保留到留存期，之后才由Reaper调用内部`PurgeSession`物理删除。
- ST-SES-008：首版Orc故障重建不承诺恢复对话历史；必须通过SSE发送状态/错误并结束或创建新Session，不能让LLM Worker缓存成为隐式权威历史。
- ST-SES-009：`PipelineSpec`四个模式字段在创建时必须通过组合校验并写入Directory、Orc和Avatar Session；任何更新请求都不得修改。需要切换输入、对话、语音输出或动作策略时必须关闭旧Session并创建新Session。

## Turn状态机

以下Turn状态机适用于包含文本输入、LLM或TTS生成输出的Pipeline；原声/变声实时直驱不创建Turn。一条Session内同一时刻最多有一个获得播放权的Turn：

```mermaid
stateDiagram-v2
    [*] --> READY
    READY --> RECOGNIZING: LIVE_AUDIO语音开始
    READY --> THINKING: TEXT_INPUT + LLM_CHAT
    READY --> SYNTHESIZING: TEXT_INPUT + BYPASS
    RECOGNIZING --> THINKING: ASR final
    THINKING --> SYNTHESIZING: 首个可合成分句
    SYNTHESIZING --> SPEAKING: 首段TTS音频
    THINKING --> READY: LLM失败或超时
    SYNTHESIZING --> READY: TTS失败或超时
    SPEAKING --> READY: LLM/TTS/播放完成或错误终止
    THINKING --> INTERRUPTING: 新语音/显式打断
    SYNTHESIZING --> INTERRUPTING: 新语音/显式打断
    SPEAKING --> INTERRUPTING: 新语音/显式打断
    INTERRUPTING --> READY: 旧generation取消确认或超时
    RECOGNIZING --> READY: 空语句/ASR取消
```

- ST-TURN-001：ASR partial只用于字幕，不创建LLM请求；VAD使用独立的`SPEECH_START/SPEECH_END`边界事件。
- ST-TURN-002：每个 ASR final 创建唯一 `turn_id`。
- ST-TURN-003：LLM token按标点、最大字符数和最大等待时间切成TTS分句；默认最大80个汉字或300 ms等待。
- ST-TURN-004：分句必须按 `segment_index` 播放；允许推理预取，不允许乱序送入Avatar。
- ST-TURN-005：一个Turn完成后保存最终文本、使用量和耗时；取消的Turn标记 `CANCELLED`，不得假装成功。
- ST-TURN-006：ASR负责识别流内VAD和端点检测并输出语音边界；Orc负责Turn转换。普通静音不释放并重新申请ASR STREAM，只有媒体轨断开、Session结束或识别流重建才释放。
- ST-TURN-007：`TEXT_INPUT`是`input_mode=TEXT`的生产入口，不产生ASR partial或VAD边界；`BYPASS`直接进入SYNTHESIZING，`LLM_CHAT`进入THINKING。该Turn与语音Turn共用generation、打断和取消语义。
- ST-TURN-008：`LIVE_AUDIO/EXTERNAL_AUDIO + BYPASS + PASSTHROUGH/VOICE_CONVERSION`不创建Turn、不产生ASR/字幕/LLM/TTS事件，也不进入对话打断状态机；音频按媒体时间戳在Avatar Worker闭环。该Pipeline收到`INTERRUPT`或`TEXT_INPUT`必须明确拒绝。
- ST-TURN-009：文本语义动作与当前Turn共享generation和媒体时间轴；旧generation的未开始动作必须丢弃，但已经完成的动作事件不能改写。显式API动作使用独立`action_id`，不因创建动作而自动递增generation。

## generation与打断

在包含LLM/TTS生成Turn的Pipeline中，`generation` 是消除迟到数据的核心机制：

1. 会话创建时 `generation=1`。
2. 用户在 `THINKING` 或 `SPEAKING` 阶段开始新的有效讲话，Orc原子递增 generation。
3. Orc取消旧 LLM/TTS RPC，清空未播放分句，并向 Avatar 发送新 generation 的 `INTERRUPT`。
4. 每个服务丢弃小于本地当前 generation 的事件。
5. 网络或线程中迟到的旧音频块即使到达，也不能再次播放。

打断完成条件是 Avatar 已停止输出旧 generation 音频，或达到默认300 ms强制截止。超时后 Worker 必须清空旧播放队列，并记录 `INTERRUPT_FORCE_FLUSH` 指标。

原声/变声直驱的SessionRecord仍保留初始`generation=1`以维持统一结构，但不因连续实时音频递增，也不使用generation切换驱动源；顺序和同步由每Session媒体时间戳、sequence及MediaAdapter/Convert流状态负责。

## AvatarAction状态与仲裁

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> REJECTED: 权限/能力/参数/状态不满足
    RECEIVED --> ACCEPTED: 校验和幂等通过
    ACCEPTED --> QUEUED: channel忙且策略为QUEUE
    ACCEPTED --> RUNNING: 到达媒体时间戳且获得channel
    QUEUED --> RUNNING: 前序动作完成
    RUNNING --> COMPLETED: 正常结束
    QUEUED --> CANCELLED: 被更高优先级替换/Session结束
    RUNNING --> CANCELLED: REPLACE/安全动作/Session结束
    REJECTED --> [*]
    COMPLETED --> [*]
    CANCELLED --> [*]
```

- ST-ACT-001：`action_id`在Session内唯一；重复提交返回同一个终态或当前状态，不得重复执行。
- ST-ACT-002：Worker按gesture、expression、gaze、posture等channel独立仲裁；口型不占这些channel。
- ST-ACT-003：固定优先级为系统/安全 > 显式API > 文本语义 > 音频反应 > 空闲，同级按规范化priority、目标媒体时间戳和action_id排序。
- ST-ACT-004：`MANUAL`禁止自动文本/音频动作，`AUDIO_REACTIVE`和`TEXT_SEMANTIC`只启用各自来源，`HYBRID`两者都启用；显式API动作在所有MotionMode都可提交，但仍受角色能力约束。
- ST-ACT-005：动作队列有界；过期或被替换必须产生明确rejected/cancelled事件，不能静默丢弃或阻塞音频/视频主循环。

## 租约状态机

```mermaid
stateDiagram-v2
    [*] --> ACQUIRED
    ACQUIRED --> ACTIVE: 绑定确认
    ACQUIRED --> EXPIRED: 未激活且TTL到期
    ACTIVE --> DRAINING: 实例摘流
    ACTIVE --> RELEASED: 正常释放
    ACTIVE --> EXPIRED: 续租失败且TTL到期
    DRAINING --> RELEASED: 任务完成
    DRAINING --> EXPIRED: 宽限到期
    RELEASED --> [*]
    EXPIRED --> [*]
```

- ST-LEASE-001：Acquire使用`(tenant_id, scope, scope_id, requirement_hash)`幂等；SESSION使用session_id，STREAM使用stream_id，TASK使用generation_id或synthesis_id。
- ST-LEASE-002：默认TTL 60秒，唯一Owner每20秒续租。Scheduler创建SESSION租约时将选中的Orc记录为Owner，Gateway只能申请和在启动失败时释放；ASR/LLM/TTS STREAM/TASK Owner为实际调用Orc，Voice Conversion STREAM Owner为实际持流Avatar Worker。Renew必须校验mTLS身份、`owner_instance_id`和`owner_epoch`，不设计Gateway到Orc的二阶段移交。
- ST-LEASE-003：实例进入 `DRAINING` 后不接收新租约，但已有租约可续期到宽限上限。
- ST-LEASE-004：释放操作重复执行必须返回成功。
- ST-LEASE-005：实例注册记录和会话租约分离；实例健康不等于租约仍有效。
- ST-LEASE-006：容量检查、租约创建和slot占用必须原子提交；并发Scheduler副本不能超卖同一实例。释放和TTL回收必须按lease_id只归还一次容量。

## 幂等规则

| 操作 | 幂等键 | 重复调用语义 |
| --- | --- | --- |
| 创建Session | tenant_id + Idempotency-Key | 请求字段（含完整PipelineSpec）相同则返回同一Session；同键不同字段返回冲突 |
| AcquireResources | tenant_id + scope + scope_id + requirement_hash | 返回同一有效租约 |
| StartSession | session_id | 已启动返回现有状态 |
| 创建AvatarSession | session_id | PipelineSpec和角色相同则返回同一avatar_session_id；不同则返回冲突 |
| Interrupt | session_id + client_event_id | 同一事件只递增一次generation |
| Stop/Close/Release | 目标ID | 已结束视为成功 |
| TTS Synthesize | synthesis_id | 同一请求不得产生两个并发有效输出 |
| Voice Conversion | voice_stream_id | 相同profile/格式返回同一有效流绑定；冲突参数拒绝 |
| AvatarAction | session_id + action_id | 返回已有accepted/rejected/running/completed/cancelled状态，不重复执行 |

幂等记录默认保存到会话终止后10分钟；业务若允许更长重试窗口，应扩大TTL。

## 取消传播

```mermaid
flowchart LR
    B["浏览器断开/打断"] --> G["Gateway"]
    G --> O["Orchestrator取消树"]
    O --> A["ASR流"]
    O --> L["LLM生成"]
    O --> T["TTS合成"]
    O --> V["Avatar播放"]
    O --> D["Session状态"]
```

- 上游 deadline 到期必须取消下游RPC。
- 服务收到取消后应该在100 ms内停止排队工作，并尽快释放GPU批处理槽。
- 已提交到不可取消的模型内核时，适配器仍必须停止向下游发布结果，并将计算标为 `cancel_pending`。
- 关闭Session的总清理deadline默认5秒；超时后返回终止状态，由Reaper继续清理。

## 错误模型

所有外部错误采用统一JSON：

```json
{
  "error": {
    "code": "SESSION_CAPACITY_EXHAUSTED",
    "message": "No avatar capacity is currently available",
    "request_id": "0198...",
    "retryable": true,
    "retry_after_ms": 1000,
    "details": {}
  }
}
```

内部 gRPC 使用标准状态码，并在 `google.rpc.Status.details` 中携带相同业务错误码。

| 业务错误码 | HTTP | gRPC | 可重试 | 处理 |
| --- | ---: | --- | --- | --- |
| INVALID_REQUEST | 400 | INVALID_ARGUMENT | 否 | 修正输入 |
| UNAUTHENTICATED | 401 | UNAUTHENTICATED | 否 | 重新认证 |
| PERMISSION_DENIED | 403 | PERMISSION_DENIED | 否 | 拒绝并审计 |
| SESSION_NOT_FOUND | 404 | NOT_FOUND | 否 | 停止旧客户端流程 |
| SESSION_STATE_CONFLICT | 409 | ABORTED | 有条件 | 重新读取版本后决定 |
| MODEL_NOT_SUPPORTED | 422 | FAILED_PRECONDITION | 否 | 更换模型/角色配置 |
| UNSUPPORTED_ACTION | 422 | FAILED_PRECONDITION | 否 | 更换动作、角色或MotionMode |
| SESSION_CAPACITY_EXHAUSTED | 429 | RESOURCE_EXHAUSTED | 是 | 按retry-after退避 |
| DEADLINE_EXCEEDED | 504 | DEADLINE_EXCEEDED | 有条件 | 仅在未产生副作用时重试 |
| UPSTREAM_UNAVAILABLE | 503 | UNAVAILABLE | 是 | 熔断、换实例或终止 |
| LEASE_EXPIRED | 409 | FAILED_PRECONDITION | 否 | 重建会话绑定 |
| INTERNAL_ERROR | 500 | INTERNAL | 否 | 记录trace并告警 |

## 重试矩阵

| 调用 | 最大尝试 | 条件 |
| --- | ---: | --- |
| Session Directory读取 | 3 | 指数退避10/30/90 ms，受总deadline约束 |
| AcquireResources | 2 | 使用同一幂等键 |
| RenewLease | 3 | 20秒周期内完成，带抖动 |
| ASR建流 | 2 | 尚未确认音频时；否则重建流并可回放最多1秒音频 |
| LLM Generate | 2 | 仅在未收到第一个delta时 |
| TTS Synthesize | 2 | 取消整句并创建新的attempt；不得拼接两次波形 |
| Voice Conversion Convert | 1条有效流 | 断流后显式重建；不得跨实例拼接并伪装连续 |
| AvatarAction | 2 | 只用同一action_id查询/重投，依赖幂等结果 |
| Avatar Create | 2 | 使用同一session幂等键 |
| WebRTC媒体 | 不做RPC重试 | ICE restart或重建PeerConnection |

禁止无限重试和重试风暴。Scheduler标记异常实例后应短暂隔离，默认30秒后进行半开探测。

## 故障决策

- Gateway故障：浏览器连接新Gateway；从Directory恢复绑定并进行WebRTC重连。
- Orc故障：首版终止当前Turn并重建会话编排；不得声称无缝恢复。
- ASR故障：重建ASR流，可回放最近不超过1秒的有界音频。
- LLM故障：首token前可换实例；首token后向用户报告本轮失败或重新开始整轮。
- TTS故障：当前分句整体重做，使用新attempt但相同segment_index。
- Voice Conversion故障：关闭当前Convert流并停止变声音频；向客户端报告错误或显式重建，不能静默回退原声。
- Avatar故障：重新分配Worker和WebRTC会话；当前口型/播放状态不保证恢复。
- Valkey/Redis短暂故障：已有媒体会话可在有限时间内继续，但禁止创建新会话；恢复后重新确认租约和版本。无法证明唯一Owner时必须终止或重建，不能静默随机路由。

## 状态验收

上述每个转换必须拥有单元测试；跨服务故障和迟到事件通过 `TEST-E2E-003`、`TEST-HA-001` 和 `TEST-HA-002` 验收，详见[规格 11：验证与验收](11-verification-plan.md)。
