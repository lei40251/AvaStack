# 规格 16：单一启动 Profile

## 已确认原则

下一代项目按全新项目实现，不继承现有代码、目录、配置或运行时行为。现有仓库只作为需求来源和反例证据，不能作为新项目兼容目标。

每次部署启动时只选择一个媒体后端和一个数字人引擎：

| 维度 | 允许值 | 同一部署实例的约束 |
| --- | --- | --- |
| 媒体后端 | `aiortc`、`livekit` | 必须且只能选择一个 |
| 数字人引擎 | 真实环境：`wav2lip`、`ditto`；Mock/CI：`test` | 必须且只能选择一个；`test`禁止进入真实模型环境 |
| Session业务组合 | `PipelineSpec`：input/conversation/speech output/motion | 部署声明支持的组合由同一套服务承载；每个Session显式提交且不可变 |

这里的“只能选择一个”只约束部署实现：同一套正在运行的部署不同时启动两种媒体基础设施，也不同时加载两种数字人模型。代码仓库包含两种媒体适配器、两种真实Avatar适配器和一个测试替身，但启动Profile只实例化其中一个媒体实现和一个Avatar实现。Session API不接受客户端指定`media_policy`或`avatar_engine`；它必须提交业务`PipelineSpec`，该组合不会改变部署组件，只能使用Profile与角色已声明的能力。

## 三个推荐 Profile

### 开发简化 Profile

```yaml
runtime:
  media_backend: aiortc
  avatar_engine: test

features:
  external_audio_ingress: false
  recording: false
  multi_participant: false
```

拓扑：

```mermaid
flowchart LR
    B["Windows浏览器"] <-->|"WebRTC localhost"| Avatar["WSL Avatar Media Worker：aiortc + Test Engine"]
    Avatar -->|"AI语音：PCM经Orc"| ASR["ASR Mock"]
    Avatar -->|"变声：直接双向PCM"| VC["Voice Conversion Mock"]
    Avatar -->|"原声：留在Worker内"| Direct["音频特征与Avatar渲染"]
    Orc["Orc"] -->|"TTS PCM / AvatarAction"| Avatar
```

这个Profile不需要GPU，适合接口、编排和一对一交互开发。Test Engine输出确定性测试帧，不加载Wav2Lip/Ditto。它不提供SIP、房间录制或多人能力；调用这些功能必须返回明确的`FEATURE_DISABLED`，不能静默模拟成功。Windows、WSL、Docker和Mock细节见[规格19](19-windows-wsl-dev.md)。

### 开发房间集成 Profile

```yaml
runtime:
  media_backend: livekit
  avatar_engine: test

features:
  external_audio_ingress: false
  recording: false
  multi_participant: true
```

拓扑：

```mermaid
flowchart LR
    B["Windows浏览器参与者"] <-->|"WebRTC"| LK["WSL本机LiveKit Room"]
    Avatar["WSL Avatar Media Worker：LiveKit Client + Test Engine"] <-->|"订阅controller并发布测试音视频"| LK
    Avatar -->|"AI语音：PCM经Orc"| ASR["ASR Mock"]
    Avatar -->|"变声：直接双向PCM"| VC["Voice Conversion Mock"]
    Avatar -->|"原声：留在Worker内"| Direct["音频特征与Test Avatar渲染"]
    Orc["Orc"] -->|"TTS PCM / AvatarAction"| Avatar
```

`dev-wsl-livekit-mock`同样不需要GPU。它用本机LiveKit Server和Test Engine验证Gateway创建Room、签发Token、controller/viewer权限、Avatar Worker作为Participant加入Room以及发布/订阅轨道；不启动Egress、真实Avatar模型、SIP、External Audio Bridge或TURN。它是开发集成Profile，不是生产拓扑的安全或高可用替代品。LiveKit官方支持本地开发服务器；项目仍使用固定版本和项目生成的本机凭据，而不是把公开开发凭据提交到仓库。[LiveKit本地开发](https://docs.livekit.io/transport/self-hosting/local/)

### 完整实时通话 Profile

```yaml
runtime:
  media_backend: livekit
  avatar_engine: ditto

features:
  external_audio_ingress: false
  recording: true
  multi_participant: true
```

拓扑：

```mermaid
flowchart LR
    B["浏览器参与者"] <-->|"WebRTC"| LK["LiveKit Room"]
    Avatar["Avatar Media Worker：LiveKit + Ditto"] <-->|"订阅音频并发布音视频"| LK
    LK --> E["LiveKit Egress"]
```

多人和录制使用这一Profile。LiveKit Server和Egress是独立基础设施；Avatar Worker通过LiveKit SDK加入Room。电话原媒体是否进入AI尚未确认，因此External Audio Bridge默认关闭，不是LiveKit Profile的固有组成。

首版“多人”定义为一名`controller`驱动AI、其他`viewer`观看和收听，不实现多人同时抢话。Gateway签发最小权限Token并维护controller版本；Avatar Worker只订阅当前controller麦克风轨，禁止把Room混音直接送入ASR。

同一个controller音轨可按Pipeline在Worker内原声直驱、由Worker直送Voice Conversion或送ASR；文本输入则不订阅上行轨。viewer权限、Room录制和媒体Profile行为不因Pipeline改变。显式动作仍从Gateway进入，不能让Room Participant用未鉴权数据消息绕过权限。

只有确认电话上行必须进入ASR且TTS必须返回原电话时，才使用单独Profile覆盖：

```yaml
features:
  external_audio_ingress: true

external_audio:
  media_adapter: grpc-pcm     # grpc-pcm | rtp
  bridge_endpoint: dns:///external-audio-bridge:50201
```

## 启动配置

基础配置必须使用强类型 Schema，未知字段和矛盾组合在进程启动前报错：

```yaml
profile: dev-wsl-mock

runtime:
  media_backend: aiortc       # aiortc | livekit
  avatar_engine: test         # Mock/CI: test；真实模型: wav2lip | ditto

features:
  voice_conversion: true
  text_input: true
  avatar_action: true
  audio_reactive_motion: true
  text_semantic_motion: true
  external_audio_ingress: false
  recording: false
  multi_participant: false
```

校验规则：

- `media_backend=aiortc`时，`external_audio_ingress`、`recording`、`multi_participant`必须全部为`false`。
- 上述任一功能为 `true` 时，`media_backend` 必须为 `livekit`。
- `recording=true`时，LiveKit Egress、持久元数据库、对象存储bucket、加密和生命周期策略必须同时通过readiness；不能只把Room内布尔值设为true。
- `external_audio_ingress=true`时，必须存在D-019 ADR、Bridge镜像、Gateway许可契约和对接测试；否则Profile校验失败。
- `avatar_engine=wav2lip`时只上报真实支持的口型能力；动作、表情和头部请求必须返回`UNSUPPORTED_ACTION`，不得伪造成功。未取得商业授权的生产Profile必须拒绝启动。
- `avatar_engine=ditto` 时，必须在 readiness 中验证动作清单、角色资产和真实首帧。
- `voice_conversion=true`时必须启动可ready的Voice Conversion Service/Mock并注册STREAM容量；为false时不启动且变声Pipeline明确拒绝。
- `text_semantic_motion=true`时Orc必须加载版本化动作规则/白名单；这不是允许它直接加载Avatar模型。
- `avatar_engine=test`只允许`dev-wsl-mock`、`dev-wsl-livekit-mock`和CI Profile；其他环境必须拒绝启动。
- 运行中不能修改这两个选择。变更 Profile 必须重启部署；已有 Session 先摘流并结束。

Compose、Helm 或进程启动器根据同一份 Profile 选择组件：

| 配置 | 启动 | 不启动 |
| --- | --- | --- |
| `aiortc + test` | WSL Gateway/Orc/模型Mock/Test Avatar Worker + Docker Valkey/Web | 真实模型、TURN、LiveKit/Egress、External Audio Bridge |
| `livekit + test` | 上述Mock控制面和模型服务 + WSL本机LiveKit Server + LiveKit Test Avatar Worker | aiortc、真实模型、Egress、TURN、SIP、External Audio Bridge |
| `aiortc + wav2lip` | 有GPU研究环境的Gateway、Orc、模型Service、Wav2Lip Avatar Media Worker、按需TURN | LiveKit Server/Egress、External Audio Bridge、Ditto Worker |
| `livekit + ditto` | Gateway、Orc、模型Service、LiveKit Server/Egress、Ditto Avatar Media Worker | aiortc PeerConnection、Wav2Lip Worker、External Audio Bridge |
| `livekit + ditto + external_audio` | 上一行全部组件 + External Audio Bridge | aiortc PeerConnection、Wav2Lip Worker |

“配置就能选择”的前提是部署启动器也读取这份Profile，而不是只让Python应用读取YAML。建议提供唯一入口：

```text
avastack up --profile dev-wsl-mock
avastack up --profile dev-wsl-livekit-mock
avastack up --profile prod-livekit
```

启动器先校验Profile，再映射到Compose profile或生成Helm values；Gateway和Worker读取解析后的同一份配置。不得同时维护一套`COMPOSE_PROFILES`和另一套应用YAML布尔值，否则两者很容易互相矛盾。

为了避免依赖、显存和许可证互相污染，建议为 `avatar-wav2lip` 和 `avatar-ditto` 构建不同镜像；它们实现相同 protobuf 契约。aiortc/LiveKit可使用不同构建目标或Provider依赖层，但仍位于同一个Avatar Worker部署边界内，不生成独立媒体微服务；业务层只依赖统一接口。

## 统一代码边界

```python
class MediaAdapter(Protocol):
    async def create_session(self, spec: MediaSessionSpec) -> MediaDescriptor: ...
    async def subscribe_audio(self, session_id: str) -> AsyncIterator[AudioFrame]: ...
    async def publish_audio(self, session_id: str, frames: AsyncIterator[AudioFrame]) -> None: ...
    async def publish_video(self, session_id: str, frames: AsyncIterator[VideoFrame]) -> None: ...
    async def interrupt(self, session_id: str, generation: int) -> None: ...
    async def close_session(self, session_id: str, reason: str) -> None: ...

class AvatarEngine(Protocol):
    @property
    def capabilities(self) -> set[str]: ...
    async def create(self, session_id: str, character_id: str) -> AvatarSession: ...
    async def drive(self, session_id: str, event: AvatarDriveEvent) -> AsyncIterator[VideoFrame]: ...
    async def interrupt(self, session_id: str, generation: int) -> None: ...
    async def close(self, session_id: str) -> None: ...
```

`MediaAdapter.interrupt`负责发送队列和已编码旧generation帧的flush，`AvatarEngine.interrupt`负责停止/屏蔽旧推理输出；Worker必须调用二者并等待完成或达到强制截止。浏览器业务状态、字幕和打断确认统一走规格08的Gateway SSE，不因MediaAdapter不同而改变。

Avatar Worker业务代码不判断当前使用哪个媒体实现。Profile先由部署启动器映射为已批准的Provider入口和基础设施清单；进程组合根再从Provider注册表加载唯一实现并注入Worker：

```python
media_provider = provider_registry.resolve("media", settings.runtime.media_backend)
avatar_provider = provider_registry.resolve("avatar", settings.runtime.avatar_engine)

media = media_provider.create(settings)
avatar = avatar_provider.create(settings)
worker = AvatarMediaWorker(media=media, avatar=avatar)
```

注册表不是任意动态导入：构建时只登记`aiortc`、`livekit`和该镜像允许的Avatar Provider，Schema拒绝未知名称；部署启动器同时验证所选Provider与待启动组件一致。推荐为Wav2Lip和Ditto分别构建镜像，并为aiortc/LiveKit提供各自依赖层或构建目标，避免未选依赖和许可证进入运行制品。无论使用单镜像Provider注册表还是组合专用镜像，`AvatarMediaWorker`都只接受已构造的`MediaAdapter`和`AvatarEngine`，没有`if media_backend == ...`业务分支。

aiortc Provider负责创建和持有浏览器PeerConnection；LiveKit Provider必须内置LiveKit客户端SDK，以受限Participant身份加入Gateway指定的Room，订阅当前controller音轨并发布数字人音视频。Gateway持有本地或生产LiveKit Server API凭据并签发短期Token；Avatar Worker只接收本Session的受限Participant Token，不读取LiveKit管理员Secret。

媒体后端和Avatar引擎协议不包含按Session选择实现的逻辑。`PipelineSpec`是明确允许的Session业务分支：Worker据此只选择MediaAdapter原声、Worker直连变声或Orc TTS这一条音频源；Orc据此决定是否创建Turn、ASR/LLM/TTS租约和文本语义动作。`MotionMode`只启停自动动作来源，显式API动作始终走能力校验。这样开发切换到生产时只替换Profile和部署组件，不修改组合语义；基础设施实现选择仍然发生在启动时。

## 可选电话路径

如果SIP客户端或业务前端直接以普通WebRTC Participant进入AvaStack，不需要本节的Bridge。只有电话原媒体本身要进入AI时，才允许在`media_backend=livekit`下启用External Audio Bridge；首版不使用LiveKit SIP：

```mermaid
flowchart LR
    Client["JsSIP 客户端"] <-->|"SIP和原有媒体"| Existing["现有 SIP Server和媒体层"]
    Existing -->|"gRPC/mTLS准入"| Gateway["Gateway"]
    Existing <-->|"双向PCM或RTP"| Bridge["External Audio Bridge"]
    Bridge -->|"LiveKit Participant"| Room["LiveKit Room"]
    Room <--> Avatar["Ditto Avatar Media Worker"]
```

现有SIP系统终止全部SIP信令和电话媒体。Gateway签发一次性媒体许可、预创建Session/Room、预热Avatar Worker并分配模型；Bridge验证许可后把电话音频作为普通Participant加入Room。详细接口和失败处理见[规格 17：可选的现有SIP系统与非SIP媒体桥](17-telephony-media-bridge.md)。

## 验收重点

- 每个 Profile 的进程清单与配置一致，未选择的模型和媒体服务没有进程、显存或端口占用。
- `aiortc` Profile 调用电话/录制/多人功能时明确拒绝。
- `dev-wsl-livekit-mock`完成无GPU的Room、权限和Avatar Participant闭环，但不把Egress或生产安全标记为已验证。
- 生产`livekit` Profile完成浏览器、多人和录制闭环；只有外部音频扩展进入范围时才要求SIP媒体闭环。
- 三个 Profile 运行相同 Gateway/OpenAPI、Orc 状态机和模型 protobuf 契约。
- 每个媒体Profile都运行原声、变声、文本播报、AI语音/文本对话及动作契约测试；Trace证明各组合只申请最小资源，变声口型/音频同源，文本不申请ASR，原声没有模型调用或伪造Turn事件。
- 切换 Profile 只修改配置和部署选择，不修改业务代码。
- Wav2Lip收到不支持动作明确拒绝；Ditto完成冻结动作集合；Test Engine确定性覆盖API/文本/音频动作仲裁。

完整接口见[规格 08](08-service-contracts.md)，部署字段见[规格 10](10-deployment-config.md)，自动化测试编号见[规格 11](11-verification-plan.md)。
