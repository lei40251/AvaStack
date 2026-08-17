# 架构 03：资源调度与会话绑定

## 这一页解决什么问题

当 ASR、LLM、TTS 和数字人都部署成多个实例时，对话编排服务（Orchestrator，简称 Orc）不能把请求随意发给一个固定地址。系统需要区分两件事：

- **选哪个模型和实例**：由资源调度器（Resource Scheduler / Model Router）负责。
- **如何完成一轮对话**：由 Orc 按会话状态编排 ASR、LLM、TTS 和数字人。

调度器只参与选择和租约管理，不应该转发持续的音频、文本或视频数据。这样可以避免它成为所有实时流量的中转瓶颈。

## Orc 如何选择 ASR、LLM 和 TTS

资源不能在创建Session时一次性全部长期占用。大量在线用户并不持续讲话；如果每个Session都预留ASR、LLM和TTS实例，会造成GPU容量虚占。调度采用三种Scope：

| Scope | 默认资源 | 释放时机 |
| --- | --- | --- |
| `SESSION` | Orchestrator、Avatar Worker | Session结束 |
| `STREAM` | ASR、Voice Conversion | 连续识别/变声流结束或重建 |
| `TASK` | LLM、TTS | generation或synthesis完成/取消 |

Gateway创建会话时只申请`SESSION`资源：

```text
AcquireResources
  tenant_id: "tenant-a"
  scope: SESSION
  scope_id: "session-123"
  requirements:
    - kind: ORCHESTRATOR
      capabilities: { realtime: "true" }
    - kind: AVATAR
      capabilities: { character_id: "avatar-01", resolution: "720p" }
```

调度器返回的是本次会话可直接访问的端点和租约，而不是仅返回一个服务名：

```text
ResourceBindings
  lease_id: "lease-789"
  scope: SESSION
  scope_id: "session-123"
  owner_instance_id: "orc-2"
  owner_epoch: 1
  expires_unix_ms: 1786597800000
  resources:
    - kind: ORCHESTRATOR
      endpoint: { instance_id: "orc-2", endpoint: "10.0.0.12:50051" }
    - kind: AVATAR
      endpoint: { instance_id: "avatar-4", endpoint: "10.0.4.14:50051" }
```

Orc仅在`LIVE_AUDIO + LLM_CHAT`麦克风流建立时申请`STREAM/ASR`，每次需要模型回复时申请`TASK/LLM`，每个TTS分句申请`TASK/TTS`。`VOICE_CONVERSION`则由绑定Avatar Worker申请并持有`STREAM/VOICE_CONVERSION`，再直连返回端点；Orc不替Worker续租也不转发变声PCM。调度器返回具体端点和短租约，但不处在后续数据路径中。字段形状以规格08冻结的proto为准，本页示例仅作示意。

### 选择依据

资源调度器可以按以下条件过滤和评分：

1. 模型能力是否匹配：语言、音色、角色、分辨率、上下文长度。
2. GPU 型号、显存余量和当前并发是否满足要求。
3. 实例是否健康、是否正在摘流、模型是否已经预热。
4. Orc 与实例之间的网络位置是否接近。
5. 租户配额、优先级和亲和/反亲和规则。

一个简单的评分思路是：

```text
score = capacity_score
      + warm_model_score
      + locality_score
      - active_session_penalty
      - recent_error_penalty
```

开发环境不需要实现完整评分。可以使用静态调度器，从配置中返回唯一实例；生产环境换成动态实现，Orc 的调用接口保持不变。

Dynamic Scheduler部署多副本时，实例过滤和容量扣减必须是一个原子预留操作。推荐在共享Valkey/Redis中使用版本检查加Lua/事务一次完成`检查容量 → 创建租约 → 占用slot`；不能由两个Scheduler副本先各自读取“还剩1个slot”后都分配成功。若不采用共享原子存储，则必须实现单Leader写入并验证故障切换，二者只能选一种。

## 什么时候选择，选择后维持多久

推荐按有状态边界选择并绑定：

| 服务 | 默认绑定粒度 | 原因 |
| --- | --- | --- |
| ASR | 一条连续麦克风轨/识别流 | 流式解码包含上下文状态；媒体轨断开、Session结束或识别流重建时释放，普通静音不反复释放 |
| LLM | 一次生成请求；模型族可按会话固定 | 单次生成必须落到同一实例，历史由 Orc 管理 |
| TTS | 一个合成任务 | 流式音频必须有序且音色配置一致 |
| Voice Conversion | 一条连续变声流 | 每条流保存音色转换状态，必须由实际持流的Avatar Worker续租 |
| 数字人 | 整个会话 | 实例持有角色、渲染和音视频时钟状态 |

不能在一个正在进行的流中途通过普通负载均衡切换实例。发生故障时，应取消当前流，再根据该服务的恢复能力重新申请资源或重建会话。

## Orc 怎么知道选中了哪个数字人 Worker

推荐采用“Gateway 建会话，调度器分配，绑定显式传递”的方式：

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant G as Gateway
    participant S as Resource Scheduler
    participant A as Avatar Worker
    participant O as Orchestrator
    participant D as Session Directory

    B->>G: 创建会话（PipelineSpec）
    G->>S: Acquire SESSION(Orchestrator + Avatar)
    S-->>G: orc-2 + avatar-4 + session_lease
    G->>A: 创建媒体会话（PipelineSpec）
    A-->>G: avatar_session_id / capabilities / WebRTC参数
    G->>O: StartSession(PipelineSpec, ResourceBindings)
    O-->>G: StartSessionResponse
    G->>D: 写入稳定Session Binding
    D-->>G: SessionRecord + version
    G-->>B: session_id + PipelineSpec + media descriptor
    opt speech_output_mode=TTS或存在动作事件
        O->>A: 使用已绑定endpoint推送TTS PCM/AvatarAction
        A-->>O: Drive/动作状态事件
    end
```

这里 Orc 不需要“猜”数字人实例，也不依赖 Kubernetes 随机选 Pod。Gateway 将 `avatar.instance_id`、`endpoint`、`lease_id` 和 `avatar_session_id` 明确传给 Orc。

所有`PipelineSpec`组合复用同一SESSION Scope的Orc和Avatar绑定，但只申请所需短租约：原声直驱不申请模型资源；变声驱动由Avatar Worker申请Voice Conversion STREAM；文本播报申请TTS TASK；AI文本对话申请LLM/TTS TASK；AI语音对话再增加ASR STREAM。显式或自动动作不新增GPU租约，统一走已绑定Orc到Avatar Worker的`AvatarAction`流。

Session Directory 保存一份可查询的绑定，供重连、故障诊断和不同 Gateway 实例接手续用：

```json
{
  "session_id": "session-123",
  "pipeline_spec": "immutable structured value",
  "orchestrator": "orc-2",
  "avatar": {
    "instance_id": "avatar-4",
    "endpoint": "10.0.4.14:50051",
    "avatar_session_id": "ava-session-456"
  },
  "session_lease_id": "lease-789",
  "status": "ACTIVE"
}
```

生产环境可用 Valkey/Redis 保存并设置 TTL；开发环境仍使用同一接口，可连接一个单节点实例。Directory只保存不可变Pipeline和稳定的Session/Avatar/Orchestrator绑定；ASR、LLM、TTS和Voice Conversion短租约由Scheduler保存，避免每个token、动作或音频块写Directory。

## 租约生命周期

每个Scope的资源租约使用规格09中的同一状态机：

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

- 创建会话时申请租约。
- Scheduler创建SESSION租约时就把本次选中的Orc写为`owner_instance_id`；只有该Orc能续租。Gateway是申请者，可以在`StartSession`失败时释放租约，但从不续租。ASR/LLM/TTS租约的Owner通常是创建它们的Orc；Voice Conversion STREAM的Owner是实际持有Convert流的Avatar Worker，只有各自Owner能续租和释放。
- 实例准备下线时进入 `DRAINING`，不再接收新会话，但继续完成旧会话。
- 会话正常结束、超时或客户端断开后释放资源。
- Orc 异常退出且无法释放时，由 TTL 自动回收，避免 GPU 配额永久泄漏。

## 为什么数字人不能只走普通 Service

Kubernetes Service适合发现一组副本，但不能表达“这个会话必须继续使用avatar-4”。如果Orc只连接`avatar-worker:50051`的普通ClusterIP，新的HTTP/2连接可能被分到任意Pod，数字人会话状态就会丢失。

数字人推荐以下任一方式：

- 调度器返回 Pod 可达地址，Orc 直接连接该实例。
- 每个 Worker 注册唯一端点，由服务网格或 xDS 按会话键定向。
- Worker 状态完全外置后再使用一致性哈希，但实时渲染状态通常不适合频繁迁移。

第一种最简单，也最容易在私有化内网中排查。

## 下一步

- 多副本下每类服务具体如何负载和故障恢复，见[架构 04：多实例负载](04-load-balancing.md)。
- Gateway 与 Orc 的职责边界，见[架构 02：Gateway 与编排](02-gateway-orchestrator.md)。
- 如何让开发环境保持单实例而生产环境无代码切换，见[架构 06：开发到生产](06-dev-to-production.md)。
