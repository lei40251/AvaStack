# 外部对接接口与参数

依据当前仓库实现整理。本文区分业务客户端接入 Studio 和模型服务替换两种方向；进程内接口见 [模块间文档](module-interfaces.md)。地址、端口随部署配置变化，以下 Studio 示例使用 http://127.0.0.1:29400；本机独立正式部署入口见 [README](../README.md#独立本地-qwen-部署)。

详细索引：[逐接口说明](#26-逐接口使用说明) · [响应与事件字段](trace-schema.md) · [WS/SSE/媒体协议字段](protocol-reference.md) · [全部文档](../README.md#文档与测试)

## 1. 通用约定

- Studio API 路径为 /api/*，JSON 使用 UTF-8；请求体上限 128 KiB
- 带 Origin 时必须等于 STUDIO_ORIGIN 或 http://localhost:<STUDIO_PORT>、http://127.0.0.1:<STUDIO_PORT>，否则 403；无 Origin 请求不会被此检查拒绝
- Studio 没有内置业务 Token 鉴权；提供的 [Caddy 配置](../deploy/Caddyfile) 使用 HTTPS 和 Basic Auth，走该入口时客户端须完成认证
- 当前没有为跨域客户端提供 CORS/OPTIONS 配置，浏览器集成优先使用同源入口
- 正常 API 响应设置 Cache-Control: no-store；错误可能是纯文本或框架默认响应，不能假设统一 JSON 错误结构
- session、turn 是服务生成的 32 位小写十六进制 UUID；不要传入任意文件路径
- 未定义路径通常由框架返回 404，已定义路径上不支持的方法通常 405；aiohttp 的 GET 路由还隐式支持 HEAD（只返回响应头，不另定义业务接口）。Qwen/Renderer 按原始 self.path 精确比较，追加 query 也可能返回 404
- HTTP 信令不承载媒体；远程使用须同时保证 WebRTC ICE/TURN 可达

## 2. 业务客户端接入 Studio

### 2.0 调用时序与参数来源

#### 会话 ID 和轮次 ID 从哪里来

`POST /api/rtc` **不需要客户端传 session 参数，也不使用请求中的 session 字段**。Studio 创建 Session 时用 `uuid.uuid4().hex` 生成 `Session.id`，在成功响应的 `session` 字段返回；客户端保存该值，用于所有后续 URL 中的 `{session}`。

`POST /api/sessions/{session}/start` 中的 `session` 就是上一步返回的值，放在 URL 路径里，请求体为空。它用于查找已有 WebRTC 会话；start 不会重新创建连接或生成新 session。一个 session 可以依次进行多轮对话。

每次手动 start 或自动语音触发时，Studio 创建 Turn，并用另一次 `uuid.uuid4().hex` 生成轮次 ID，保存在 `turn.trace.identifier`。手动模式从 start 响应的 `turn` 获取；自动模式从 trace 响应的 `turn` 获取。下载已保存轮次时，优先使用 `saved_turn` 或 turns 列表中的 `turn`，因为当前轮次不一定已落盘。

示例：rtc 返回 `{"session":"aaa...","type":"answer","sdp":"..."}` → 调用 `POST /api/sessions/aaa.../start` → 返回 `{"session":"aaa...","turn":"bbb...",...}` → 保存完成后下载 `GET /api/sessions/aaa.../turns/bbb...`。这里 aaa...、bbb... 仅为关系示意，实际必须使用完整的 32 位 ID。

#### 建立连接

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant C as 业务客户端
    participant W as 浏览器WebRTC
    participant S as Studio
    C->>W: 获取麦克风
    C->>S: GET /api/ice
    S-->>C: ICE配置，不含session
    C->>W: 创建PeerConnection并添加音频和下行视频
    C->>W: createOffer并setLocalDescription
    W-->>C: ICE gathering完成后的type和sdp
    C->>S: POST /api/rtc，type/sdp/auto/连接选项
    Note over S: 创建Session，生成session ID并协商Answer
    S-->>C: session / type=answer / sdp
    C->>C: 保存session，后续URL原样复用
    C->>W: setRemoteDescription(answer)
    W->>S: ICE/DTLS建连
    Note over W,S: connected后持续音频上行和占位媒体下行
```

[静态 SVG 预览](diagrams/external-api-1.svg)

#### 单轮录音、处理和查询（同一 session 可重复）

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant C as 业务客户端
    participant S as Studio
    participant W as 浏览器媒体
    Note over C,S: 手动start需连接和麦克风已就绪
    par 本轮录音与处理
        alt auto=false
            C->>S: POST /sessions/{session}/start
            S-->>C: 新turn的基础快照
            Note over S,W: 录音期间音频持续上行，ASR并行处理
            C->>S: POST /sessions/{session}/stop
            S-->>C: 当前快照，不代表整轮完成
        else auto=true
            Note over S: 有声触发新turn，静音或限制结束输入
        end
        Note over S: 终稿、生成、合成及可选渲染
        S-->>W: 回复音频和视频
        S->>S: 等播放结束并保存诊断
    and 查询本轮状态
        loop 直到saved_turn指向目标turn或遇到错误
            C->>S: GET /sessions/{session}/trace
            S-->>C: 当前状态、预览及saved_turn
        end
    end
    opt 本轮确已保存
        C->>S: GET /sessions/{session}/turns/{turn}
        S-->>C: 轮次JSON
    end
```

[静态 SVG 预览](diagrams/external-api-2.svg)

图中 `/sessions/...` 均省略公共前缀 `/api`。查询与录音/处理/播放并行；这里的循环只等待目标轮次保存，不表示客户端必须停止后台轮询。模型失败也可能保存诊断；收到 trace 404 则改查已保存列表。

#### 断开与诊断导出

```mermaid
%%{init: {"themeVariables":{"fontSize":"12px"},"sequence":{"useMaxWidth":true,"actorFontSize":12,"messageFontSize":12,"noteFontSize":12,"actorMargin":24,"width":110,"height":36,"messageMargin":22,"boxMargin":8,"noteMargin":8,"mirrorActors":true}}}%%
sequenceDiagram
    participant C as 业务客户端
    participant S as Studio
    participant W as 浏览器WebRTC
    C->>S: DELETE /api/sessions/{session}
    S-->>C: closed=true
    C->>W: 关闭PeerConnection并停止麦克风
    C->>S: GET /api/sessions/{session}/capture
    S-->>C: active / pending / available / capture
    alt available=true
        C->>S: GET /api/sessions/{session}/capture.zip
        S-->>C: ZIP文件
    else active或pending仍为true
        Note over C: 等待后重新查capture，设置业务重试期限
    else 已结束且没有文件
        Note over C: 无可下载诊断，不无限等待available
    end
```

[静态 SVG 预览](diagrams/external-api-3.svg)


图中的自动与手动是两种接入方式；当前自带网页固定发送 `auto:true`，没有调用 start/stop 的手动按钮。收到 rtc HTTP 成功响应不等于媒体已 connected；start 仍可能因连接或麦克风未就绪返回 409。

#### 客户端请求参数来源表

| 接口/参数 | 谁产生、如何取得 | 传递方式与复用范围 |
| --- | --- | --- |
| API 根地址 BASE | 集成方根据部署域名/端口配置；自带网页使用同源相对路径 | 拼接 /api/*，不是从 rtc 返回 |
| Origin 请求头 | 浏览器按页面来源自动添加；服务端允许来源由部署配置确定 | 无需放进 JSON；自定义客户端按通用约定处理 |
| Basic Auth 凭据 | 部署方为 Caddy 配置，用户/集成方取得对应账号密码 | 代理入口的 HTTP 认证，不是 session |
| rtc.type / rtc.sdp | 浏览器 createOffer、setLocalDescription 后，等待 ICE gathering，再读取 peer.localDescription | JSON 请求体；不能复制文档占位 SDP |
| rtc.auto | 集成方选择录音模式；自带网页固定 true | 创建会话时提交，后续 start 不接受 auto |
| uplink_loss.mode / target | 自带网页弱网模式、目标下拉选项；自定义客户端自行配置 | 仅创建连接时提交 |
| uplink_loss.percent / burst_length | 自带网页表单值经 Number 转换；自定义客户端传整数 | 省略时后端补默认值 |
| uplink_loss.seed | 自定义客户端可指定整数；自带网页未提交 | 后端补 20261205，影响可复现模拟 |
| rtp_repair.video_fec | 自带网页 RTP 纠错选项 repairMode | 自定义客户端可独立配置三个字段 |
| rtp_repair.audio_red / twcc | 自带网页按 repairMode !== "off" 计算布尔值 | 省略时后端各补 true；不是从 ICE 返回 |
| start/stop/trace/DELETE 路径 session | rtc 成功响应的 session | 原样放进 URL；同一连接多轮共用 |
| turns/capture/capture.zip 路径 session | 当前或历史 rtc 响应中保存的 session | 断开前保存到业务状态；自带网页也记入 localStorage |
| 轮次下载路径 turn | start/trace 的 turn，或 trace.saved_turn / turns 列表的 turn | 下载应等保存完成；不是客户端随机生成 |
| start / stop 请求体 | 无 | 不需要再次提交 session、turn、SDP 或音频 |
| trace / turns / capture 查询参数 | 无 | ID 均在路径，不需要额外 query 参数 |

浏览器选择的 Opus/PCMA、VP8/H264 由 setCodecPreferences 写入协商结果，最终体现于 SDP；rtc 没有单独的 audio_codec/video_codec JSON 字段。

#### 响应字段的生成位置

| 响应字段 | 来源及后续用途 |
| --- | --- |
| iceServers[].urls | Settings 根据 TURN_URL 生成；浏览器原样用于 PeerConnection |
| iceServers[].username / credential | Settings.ice_servers() 用过期时间、browser 标识及 turn_secret 计算；浏览器原样使用 |
| iceTransportPolicy | STUDIO_ICE_RELAY_ONLY=1 时服务端返回 relay |
| rtc.session | Session 构造时生成；作为后续 session 路径参数 |
| rtc.type / sdp | aiortc 创建 Answer，并在 setLocalDescription 后读取本地完整 SDP；客户端应用到远端描述 |
| 快照 session / turn | Trace 保存的 Session.id 和 Turn 创建时生成的标识 |
| auto / busy / capture_ended / saved_turn | 分别来自 Session 的模式、处理任务状态、采集任务结束标记、最近保存成功的轮次 ID |
| status | Turn/Session 按录音、处理、播放、完成、失败和取消流程更新 |
| started_utc_ms | Trace 初始化时读取 time.time_ns()，换算 Unix 毫秒 |
| events[].ms / stage / 额外字段 | Trace.mark() 记录单调时钟差、调用点的事件名与上下文数据；input.last_voice 由最后有声帧时间补入 |
| duration_ms | Trace.snapshot() 根据阶段起止事件计算差值，缺少事件就不生成对应指标 |
| modules.*.state / elapsed_ms | Trace.snapshot() 根据起止事件、失败阶段和轮次状态推导 |
| slowest_completed_stage | 从已完成阶段耗时中选最大项 |
| asr_preview / reply_preview | ModelClients 解析 ASR 结果和 LLM 增量后更新，snapshot(live=true) 才附带 |
| rtp_delta[].type / kind / ssrc / 计数 | aiortc getStats() 的本轮前后快照匹配并求差，字段可能不齐 |
| turns 列表字段 | 从磁盘轮次 JSON 中提取 turn/status/started_utc_ms |
| capture.active / pending / available / capture | HTTP 入口检查活动会话、抓包写线程和允许下载的文件计算 |
| DELETE.closed / healthz.ready | 对应处理函数返回的固定 true；ready 不代表模型全链路已验收 |

#### 手动模式最小调用片段

以下函数接收已用 GET /api/ice 响应创建、并挂好麦克风、下行视频和 track 播放事件的 `peer`。示例展示 ID 的实际传递；省略的 request 封装须在非 2xx 时抛错。

```javascript
async function connectManual(peer, waitForIceComplete, request) {
  await peer.setLocalDescription(await peer.createOffer())
  await waitForIceComplete(peer)
  const {type, sdp} = peer.localDescription
  const answer = await request("/api/rtc", "POST", {type, sdp, auto: false})
  const session = answer.session
  await peer.setRemoteDescription({type: answer.type, sdp: answer.sdp})
  return session
}

// 连接 connected 且 Studio 收到麦克风后，才开始手动录音
async function startTurn(session, request) {
  const snapshot = await request("/api/sessions/" + session + "/start", "POST")
  const turn = snapshot.turn
  return {session, turn}
}

// 用户结束讲话时调用；该 HTTP 返回不代表整轮处理完成
async function stopTurn(session, request) {
  return await request("/api/sessions/" + session + "/stop", "POST")
}
```

### 2.1 路由总表

下表成功响应默认 HTTP 200；未列出的框架/依赖异常不保证映射为固定业务状态码。

| 方法与路径 | 请求参数 | 成功响应 | 主要错误 |
| --- | --- | --- | --- |
| GET /healthz | 无 | {"ready":true}，只表示 HTTP 服务就绪 | 不验证整条模型链路 |
| GET /api/demo | 无 | mode_picker、tts_engines | 403 Origin |
| GET /api/ice | 无 | ICE 配置，见下文 | 403 Origin |
| POST /api/rtc | JSON Offer，见下文 | session、type、sdp | 400 参数或媒体轨不匹配；503 会话满 |
| POST /api/sessions/{session}/start | 无请求体 | 轮次快照，不带预览 | 404 会话结束；409 未连接麦克风或上一轮忙 |
| POST /api/sessions/{session}/stop | 无请求体 | 当前轮次快照，不带预览 | 404；409 当前没有轮次 |
| GET /api/sessions/{session}/trace | 无 | 实时快照与会话字段 | 404 会话结束 |
| DELETE /api/sessions/{session} | 无 | {"closed":true}；不存在也成功 | 403 Origin |
| GET /api/sessions/{session}/turns | 无 | 最近保存的最多 30 轮摘要数组，按修改时间倒序 | 404 ID 格式不合法；无文件返回 [] |
| GET /api/sessions/{session}/turns/{turn} | 无 | 附件 <turn>.json | 404 ID 非法或文件不存在 |
| GET /api/sessions/{session}/capture | 无 | active、pending、available、capture 布尔值 | 404 ID 格式非法 |
| GET /api/sessions/{session}/capture.zip | 无 | application/zip 附件 studio-<session>.zip | 409 会话活动/仍在写入；404 无文件或 ID 非法 |

所有 /api/* 路由均受 Origin 检查。stop 只要求 session.current_turn 存在；重复结束调用不会另建轮次。下载及列表接口读落盘文件，会话结束后仍可使用；若没有任何轮次或抓包文件，capture.available 保持 false，ZIP 返回 404；trace/start/stop 仅限活动会话。

### 2.2 ICE 配置

```json
{"iceServers":[{"urls":"turn:turn.example.com:3478?transport=udp","username":"<过期秒时间戳>:browser","credential":"<临时签名>"}],"iceTransportPolicy":"relay"}
```

iceServers 为数组；未配置 TURN_URL 时为空。iceTransportPolicy 仅在 STUDIO_ICE_RELAY_ONLY=1 时返回 relay。username/credential 是 HMAC-SHA1 共享密钥派生的一小时临时凭据，不是固定账号；客户端原样传给 RTCPeerConnection，重连前重新获取。

### 2.3 创建 WebRTC 会话

```json
{
  "type": "offer",
  "sdp": "<浏览器生成且包含 ICE candidates 的完整 Offer SDP>",
  "auto": true,
  "uplink_loss": {"mode":"off","percent":10,"burst_length":2,"seed":20261205,"target":"audio"},
  "rtp_repair": {"video_fec":"auto","audio_red":true,"twcc":true}
}
```

| 字段 | 类型 | 必填/默认 | 约束及含义 |
| --- | --- | --- | --- |
| type | string | 必填 | 必须为 offer |
| sdp | string | 必填 | 对话可仅提供 sendrecv 音频轨，支持下行视频时增加 recvonly 视频轨。直驱或指定头像必须提供视频轨 |
| mode | string | 否，conversation | direct 启用服务端原声直驱，要求配置 STUDIO_DIRECT_RENDER_URL |
| auto | boolean | 否，false | 仅 JSON true 开启自动分轮；手动模式调用 start/stop |
| tts_engine | string | 否，melo | 对话会话使用的语音引擎。可用值由 `/api/demo` 的 `tts_engines` 返回；支持 `melo`、`moss`、`kokoro`。原声直驱不使用 TTS。 |
| uplink_loss | object/null | 否，默认关闭 | 下表连接级模拟选项，未知键拒绝 |
| rtp_repair | object/null | 否，使用默认选项 | 下表纠错选项，未知键拒绝 |

| uplink_loss 字段 | 类型 | 默认 | 允许值 |
| --- | --- | --- | --- |
| mode | string | off | off / random / burst |
| percent | integer | 10 | 1–50，即使 off 仍校验 |
| burst_length | integer | 2 | 1–6，连续丢包长度 |
| seed | integer | 20261205 | 0–4294967295 |
| target | string | audio | audio 上行音频；video 下行视频；all 两者 |

丢包模拟先保留 50 包预热；random 按概率，burst 按周期突发，percent 不是实际网络丢包统计。

| rtp_repair 字段 | 类型 | 默认 | 允许值/含义 |
| --- | --- | --- | --- |
| video_fec | string | auto | auto 按协商能力和近期反馈调整视频冗余，无损时可暂停发纠错包。off 关闭视频 FEC，保留已协商的 NACK/RTX。ulpfec / flexfec 指定纠错方式，需对端支持 |
| audio_red | boolean | true | 允许协商音频 RED |
| twcc | boolean | true | 允许协商传输反馈 |

这些选项只允许协商能力，实际启用取决于 Offer。auto 优先 FlexFEC，否则尝试 RED+ULPFEC；手选不可用时不保证回退。Opus FEC、PCMA PLC 由服务端环境开关控制，不是这些字段的子选项。

成功：
```json
{"session":"0123456789abcdef0123456789abcdef","type":"answer","sdp":"<完整 Answer SDP>","tts_engine":"melo"}
```

每个 Studio 进程默认接纳 4 个会话，可用正整数 `STUDIO_MAX_SESSIONS` 调整。协商和释放期间也占用名额。WebRTC 会话最长一小时，纯音频对话跳过渲染。信令接口等待完整 Answer；未提供单独 trickle ICE candidate 路由。客户端应等本地 ICE gathering 完成后提交 Offer，再 setRemoteDescription(answer)。媒体通过浏览器 track 事件接收；结束必须 DELETE 会话并关闭本地 PeerConnection/麦克风。

调用顺序：获取 ICE → 创建音频上行与音视频下行 transceiver → gathering 完成 → POST Offer → 应用 Answer → 连接就绪 → 自动对话或 start/stop → trace 轮询 → 下载已保存轮次 → DELETE → 等 capture 可用 → 下载 ZIP。当前网页 trace 轮询间隔为 400 ms。

#### 服务端原声直驱

`docker compose -f compose.direct.yaml up -d --build` 启动独立的 Studio 和模拟 Renderer，HTTP 入口为 `127.0.0.1:29500`。用 `POST /api/rtc` 的 `mode: "direct"` 建立会话，连接后持续收音。查询 `/api/sessions/{session}/trace` 可查看 Renderer 状态、收到的配对数、缓冲与丢弃数。用 `DELETE /api/sessions/{session}` 结束会话；直驱模式下 start、stop 均返回 409。

每个会话使用一条 Renderer WebSocket 连接。Studio 每条二进制消息发送 640 字节的 16 kHz 单声道 s16le PCM（20 ms）。Renderer 每条返回消息对应两块音频，依次为从 0 开始的 4 字节大端序号、原样回传的 1280 字节 PCM 和一张 JPEG。Studio 校验序号和 PCM，将两个音频块与视频帧排到同一个 40 ms 播放时隙。模拟 Renderer 的测试画面亮度随 PCM 峰值变化。

真实 Renderer 使用 `python -m studio.renderer.wav2lip_renderer <INT8 XML> <头像目录>`。它监听本机 29501，使用 OpenVINO `GPU`，每批推理两帧。运行环境需要将 `services` 加入 `PYTHONPATH`，并安装 Studio 依赖及 `openvino`、`opencv-python-headless`、`librosa` 和 `scipy`。头像目录使用 xavatar 的 `full_imgs`、`face_imgs` 和 `coords.pkl`，脸部裁图须为 256×256。Studio 在同一主机原生运行时，将 `STUDIO_DIRECT_RENDER_URL` 指向 `ws://127.0.0.1:29501/stream`。

配置 `STUDIO_DIRECT_RENDER_URL` 后，对话模式默认复用会话级 Renderer 连接。收音、识别和等待回复时持续送静音，使用头像序列作为动态待机画面。播报时送 TTS PCM，由 Renderer 返回配对的口型帧。插话打断会丢弃旧回复尚未发送的音视频并恢复静音输入。设置 `STUDIO_RENDER_REPLY_STREAMING=0` 可使用原来的逐轮播放路径。

真实 Renderer 为两个相邻视频帧分别提取 16 列 mel 特征，并等待 160 ms 的后续音频上下文，再按原序返回配对结果。实时验收可运行 `tests/integration/bench_wav2lip_direct.py <INT8 XML> <头像目录>`，它使用独立的临时 Studio、Renderer 与 WebRTC 客户端。

直驱优先协商 H.264，也支持 VP8。Studio 为新建直驱播放缓冲预留 14 个 40 ms 时隙，音频可先于对应口型进入缓冲。上行短时断续时补静音以维持动作，Renderer 断连时可自动重连。`STUDIO_DIRECT_VIDEO_DELAY_MS` 设置视频发送补偿，默认 55 ms，范围 0–80 ms。音视频仍使用同一媒体时隙。

### 2.4 状态、轮次与下载字段

直驱 trace 返回 [直驱状态字段](trace-schema.md#直驱状态)，对话 trace 附带：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| auto | boolean | 本连接自动分轮开关 |
| busy | boolean | 本轮处理任务仍在执行，包含录音和播放阶段 |
| capture_ended | boolean | 麦克风接收任务是否已结束 |
| saved_turn | string/null | 最近已落盘轮次 ID |

尚无轮次时只返回上述字段。有轮次时合并以下快照：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| session / turn | string | 会话/轮次 ID |
| status | string | recording / processing / playing / complete / failed / cancelled |
| started_utc_ms | integer | 本轮开始 UTC Unix 毫秒时间戳 |
| duration_ms | object | 已有起止事件的阶段耗时及延迟，单位 ms；未完成的指标可缺失 |
| modules | object | asr/llm/tts/render/media，各含 state 和 elapsed_ms |
| modules.*.state | string | waiting / running / complete / stopped / failed |
| modules.*.elapsed_ms | number/null | 阶段耗时或实时运行耗时 |
| slowest_completed_stage | string/null | 已完成 llm/tts/render/asr_tail 中最大耗时项，不是严格因果瓶颈判断 |
| events | array | {ms, stage, ...}；ms 相对本轮起点，额外字段随事件变化 |
| asr_preview / reply_preview | string | 仅实时 trace 返回，最多保留末尾 500 字符 |
| rtp_delta | array，可缺失 | 按 type/kind/ssrc 唯一匹配前后快照，含三项标识及可用计数差值。缺基线、匹配不唯一或收发总数回退时仅返回标识 |

duration_ms 的键可含 asr、llm、tts、render、media、after_input_to_asr、after_voice_to_audio、after_input_to_audio、after_input_to_video。分句模式阶段有重叠，不应相加作为总耗时；首帧指标为服务端交帧时间，不是扬声器实际出声时间。

失败查看 events 中最后的 failure，含 at（阶段）和 error；取消查看 cancelled。保存的 JSON 不含文本预览。turns 列表元素仅含 turn、status、started_utc_ms。capture 的 active 表示会话活动，pending 表示写线程未结束，available 表示有文件且两者均结束，capture 表示存在媒体抓包。未开启抓包也可能下载仅含轮次日志的 ZIP。

### 2.5 HTTP 示例

```bash
BASE=http://127.0.0.1:29400
curl -fsS "$BASE/api/ice"
# offer.json 必须是实际浏览器生成的 SDP 和连接参数
curl -fsS "$BASE/api/rtc" -H 'Content-Type: application/json' --data-binary @offer.json
# 替换为创建结果中的 session
SESSION=0123456789abcdef0123456789abcdef
curl -fsS "$BASE/api/sessions/$SESSION/trace"
curl -fsS -X DELETE "$BASE/api/sessions/$SESSION"
curl -fsS "$BASE/api/sessions/$SESSION/capture"
# available=true 后下载
curl -fS "$BASE/api/sessions/$SESSION/capture.zip" -o session.zip
```

### 2.6 逐接口使用说明

以下每项均受第 1 节通用约定约束。响应快照的完整嵌套字段见 [轮次与诊断字典](trace-schema.md)，模型消息逐字段解释见 [协议字典](protocol-reference.md)。

#### GET /healthz：检查 Studio HTTP 服务就绪

- **功能/时机**：供容器、探针或集成方判断 HTTP 应用能否响应；不调用 ASR、LLM、TTS、Renderer，也不创建会话
- **请求**：无路径参数、无 query、无 Body；不在 /api/ 下，因此不执行 API Origin 中间件检查；通过 Caddy 时仍需代理认证
- **响应**：200 application/json，`{"ready":true}`；ready 为处理函数写入的固定布尔值，无其他状态或模型能力字段
- **失败处理**：无法连接或非 2xx 时检查监听、代理及进程；200 之后仍需完成真实对话验收
- **实现**：`__main__.py:create_app.health`

#### GET /api/ice：获取建立 WebRTC 连接所需的 ICE 配置

- **功能/时机**：客户端创建 RTCPeerConnection 前调用；不创建 session，不分配 turn，不返回 SDP
- **请求**：无路径参数、无 query、无 Body；Origin 来源见第 1 节
- **响应**：200 JSON，字段如下；无 TURN 时为 `{"iceServers":[]}`

| 字段 | 类型、范围/缺省 | 含义、生成来源与使用方法 |
| --- | --- | --- |
| iceServers | array，0 或 1 项 | Settings.ice_servers("browser") 创建；原样传入 RTCPeerConnection 配置 |
| iceServers[].urls | string，部署的 TURN URI | 来自 TURN_URL；必须能由访问网页的设备到达，不一定等于容器内部地址 |
| iceServers[].username | string，"<expiry>:browser" | expiry=time.time() 取整+3600 秒；browser 是此路由写死的用途标识，不是 session |
| iceServers[].credential | string，Base64 | 使用 turn_secret 对完整 username 做 HMAC-SHA1，再 Base64；由服务端生成，客户端不重算 |
| iceTransportPolicy | string，可缺失 | 仅 STUDIO_ICE_RELAY_ONLY=1 时为 relay；缺失时交浏览器默认策略 |

凭据随时间过期，重新连接前重新获取；API 返回只说明已生成配置，不证明 TURN 可达。403 表示 Origin 被拒绝；当前没有在此路由测试 TURN。实现：`__main__.py:ice`、`config.py:Settings.ice_servers`。

#### POST /api/rtc：根据 Offer 建立一个 WebRTC 会话

- **功能/时机**：在获取麦克风、添加音频轨及所需的下行视频 transceiver、完成本地 Offer/ICE gathering 后调用一次
- **请求位置**：Content-Type: application/json，Body 为第 2.3 节对象；无 session 路径参数、无 query
- **输入来源**：type/sdp 来自 peer.localDescription；auto 来自接入方式；uplink_loss/rtp_repair 来自用户或集成配置
- **参数范围**：字段表见第 2.3 节；更详细的逐字段处理、未知字段行为见 [信令字段](protocol-reference.md#1-http-信令和连接选项)
- **副作用**：创建 RTCPeerConnection 与 Session、注册音频采集、按协商添加下行轨、安装 RTC 包装、创建一小时回收任务
- **成功响应**：200 JSON；此时还应等待 PeerConnection connected，不能立即假设 start 一定成功

| 字段 | 类型/范围 | 由来与用途 |
| --- | --- | --- |
| session | string，32 位小写十六进制 | Session 构造时 uuid.uuid4().hex；保存后代入后续 URL 的 {session} |
| type | string，固定 answer | HTTP 处理函数写入；传给 setRemoteDescription |
| sdp | string，当前连接完整 Answer | aiortc createAnswer 与本地 ICE 收集后读取 pc.localDescription.sdp；原样用于 setRemoteDescription |

错误：400 顶层对象/type/sdp、扩展选项或缺少模式要求的媒体轨；503 已达到会话上限；请求 JSON 文本本身无法解析、非法 SDP、协商不兼容、依赖异常等不保证是 400，可能为框架 500。setLocalDescription 限 20 秒，超时会清理新会话；客户端失败后应清理本地轨和 PeerConnection，重新创建 Offer 再连接。当前无单独追加 candidate、恢复旧 session 或修改 auto 的接口。实现：`__main__.py:offer`。

#### POST /api/sessions/{session}/start：在已有连接上开始一轮手动录音

- **功能/时机**：用户按“开始录音”时调用；会创建 Turn 和后台处理任务，ASR 随录音并行接收
- **请求**：路径参数如下；无 query、无需 Body，处理函数不读取 Body；不传 turn、不传 SDP、不在 HTTP 中传音频
- **前置条件**：pc.connectionState=connected；音频采集任务存在且未结束；上一轮任务已完成
- **模式**：创建连接时使用 auto=false 以便手动开轮。Demo 的 auto=true 长连接会话调用 start 或 stop 返回 HTTP 409。

| 参数 | 位置/类型 | 必填、范围 | 含义与来源 |
| --- | --- | --- | --- |
| session | URL 路径/string | 必填，必须能匹配当前活动 sessions 字典中的键 | rtc 响应的 session；标识已有连接；服务端以原字符串查找，不在此路由额外正则校验 |

**响应**：200 为 [基础轮次快照](trace-schema.md#1-基础轮次快照)，新 turn、status=recording；不带 auto/busy/capture_ended/saved_turn，也不带文本预览。新一轮通常仅有 input.start 事件、空 duration_ms 和各阶段 waiting，后台任务何时开始由事件循环调度决定。

```http
POST /api/sessions/0123456789abcdef0123456789abcdef/start
```

返回中的 `turn` 是本次新生成的轮次 ID；同一 session 下次 start 会生成另一个 turn。404 文本“会话已结束”；409 文本“请等待音频输入和媒体连接”或“上一轮还在处理”。409 不表示应重新创建会话，先检查当前连接、采集和 busy；避免重复 start。实现：`__main__.py:start → Session.begin → open_turn`。

#### POST /api/sessions/{session}/stop：结束当前轮次的输入

- **功能/时机**：用户结束讲话时调用；向音频队列投递 None，ASR 完成终稿后继续生成、合成、播放
- **请求**：session 为 rtc 返回的活动会话 ID，URL 路径/string/必填；无 query、无需 Body；不接收指定 turn 的能力
- **响应**：200 基础轮次快照，不含实时预览和会话附加字段；首次正常结束录音后 status=processing，但不代表 ASR/LLM/TTS 已完成
- **重复调用**：如果已有 turn 但录音已结束，Turn.end() 不重复投递 None，返回该轮当前状态，可能 playing/complete/failed/cancelled
- **错误**：404 会话不存在；409 文本“当前没有录音”只在 session.current_turn 为 None 时触发；实际并不要求 turn.recording 仍为 true
- **来源/副作用**：处理函数调用当前 session.current_turn.end()，默认 reason=user；系统超时/VAD 也可能更早结束输入
- **实现**：`__main__.py:stop → Turn.end`；完成情况继续查 trace，不应把 stop 的 HTTP 耗时当整轮耗时

#### GET /api/sessions/{session}/trace：查询当前轮次处理进度和实时诊断

**功能**：让页面或业务程序知道“是否在录音、识别出了什么、回复生成到哪里、是否正在播放、是否失败、最近哪轮已保存”。它返回内存状态快照，不启动识别、不改变录音、不等待本轮结束、不返回音频/视频文件，也不读取任意历史 turn。

**调用时机**：rtc 成功后可开始查询；当前网页每 400 ms 查询一次，400 ms 是客户端选择，服务端没有强制该周期。会话回收后用 turns/下载接口查看已保存结果，trace 本身会 404。

| 请求参数 | 位置 | 类型、必填/范围 | 具体含义与来源 |
| --- | --- | --- | --- |
| session | URL 路径 | string、必填；匹配活动会话键 | 来自同一次 POST /api/rtc 的响应 session，原样复用；不是 turn，不由页面随机生成 |
| query | 无 | 无已定义业务查询字段 | 不能通过 ?turn=... 选择历史轮次；不能在此调整 auto、纠错或刷新频率 |
| Body | 无 | GET 不需要 | 处理函数不读取 Body |
| Origin | HTTP 头，浏览器生成 | 有值时必须匹配第 1 节白名单 | 表示请求页面来源，用于 Origin 检查；不是会话身份凭证 |

**无轮次响应示例**（实际值随采集状态变化）：

```json
{"auto":true,"busy":false,"capture_ended":false,"saved_turn":null}
```

无轮次时 `session/turn/status/modules/events` 等字段均缺失，不应将缺失解析为网络错误。有当前轮次时，返回 `Trace.snapshot(live=true)`，再合并四个会话字段：

| 响应部分 | 具体意义与来源 | 业务使用建议 |
| --- | --- | --- |
| session / turn | Trace 保存的会话 ID/当前轮次 ID | 验证当前页面对应哪轮；不是新连接标识 |
| status | 当前轮次状态机状态 | recording 收音；processing 输入已结束；playing 已安排播放；complete/failed/cancelled 为轮次结果 |
| asr_preview / reply_preview | ModelClients 更新的识别/回复预览，末尾最多 500 字符 | 用于实时字幕；不是完整持久化转写或永久聊天记录 |
| modules | Trace 根据各阶段 start/end/failure 事件计算 | 展示阶段等待、运行、完成或失败；LLM/TTS 可同时 running |
| duration_ms / events / slowest_completed_stage / rtp_delta | 阶段时间、事件及 RTP 差值 | 定位等待和错误；逐字段定义与计算式见诊断字典 |
| auto | Session.auto；当前连接建立时的模式 | 判断是否还需业务手动 start/stop |
| busy | job 存在且尚未 done | 包含录音、模型处理、播放、尾部等待和保存；false 不等于连接断开 |
| capture_ended | receive 任务 finally 设置 | true 表示麦克风读取已退出，不代表回复已播放完或历史抓包已写完 |
| saved_turn | Session.last_saved_turn，初始 null，save 成功后更新 | 用作轮次下载 ID；可能仍是上一轮，须与当前 turn 比较 |

```json
{
  "session":"0123456789abcdef0123456789abcdef",
  "turn":"fedcba9876543210fedcba9876543210",
  "status":"recording",
  "started_utc_ms":1796500000000,
  "duration_ms":{},
  "modules":{
    "asr":{"state":"waiting","elapsed_ms":null},
    "llm":{"state":"waiting","elapsed_ms":null},
    "tts":{"state":"waiting","elapsed_ms":null},
    "render":{"state":"waiting","elapsed_ms":null},
    "media":{"state":"waiting","elapsed_ms":null}
  },
  "slowest_completed_stage":null,
  "events":[{"ms":0.01,"stage":"input.start"}],
  "asr_preview":"",
  "reply_preview":"",
  "auto":false,
  "busy":true,
  "capture_ended":false,
  "saved_turn":null
}
```

失败时仍可能 HTTP 200，下面是响应中的关键字段摘录（其他基础字段按前文同时返回）：

```json
{"status":"failed","events":[{"ms":8400.12,"stage":"failure","at":"asr","error":"asr_no_speech"}],"auto":false,"busy":false,"capture_ended":false,"saved_turn":"fedcba9876543210fedcba9876543210"}
```

该例表示本轮识别没有可用离线文本，处理任务已结束，麦克风接收任务仍在，且失败轮次的诊断已经保存；不表示HTTP查询失败或WebRTC必然断开。

这是初建轮次、后台 ASR 尚未运行时的结构示例；时间戳仅示意，实际会持续增加事件。不带 rtp_delta 是允许情况。**错误响应**：404 文本“会话已结束”，403 文本“Origin 不匹配”。轮次模型失败通常仍为 HTTP 200，status=failed，events 中含 failure；客户端必须同时检查 HTTP 状态和业务状态。实现：`__main__.py:trace → Trace.snapshot(live=True)`。

#### DELETE /api/sessions/{session}：释放会话与连接资源

- **功能/时机**：用户断开、页面退出或主动取消时调用；结束录音、取消未完成任务、保存轮次诊断、关闭 PeerConnection 和抓包写入
- **请求**：session，路径/string/必填，取自 rtc 响应；无 query、无需 Body；没有 turn 参数，作用于整条连接
- **响应**：200 `{"closed":true}`；closed 为固定 true，表示此请求处理完毕，不证明曾存在该 session；重复/不存在仍成功
- **状态影响**：正常关闭会使正在进行的轮次 cancelled；已完成轮次保持已有结果。失败/关闭事件负责移除活动会话映射
- **客户端后续**：停止本地麦克风，关闭本地 PeerConnection，保留 session 供历史下载；需要新连接时重新 rtc，不复活旧 session
- **错误**：Origin 403；保存或关闭异常可能导致框架错误，不能一律视为已成功落盘
- **实现**：`__main__.py:close → Session.close`

#### GET /api/sessions/{session}/turns：列出已保存轮次

- **功能/时机**：查询该 session 的历史文件，供导出列表使用；活动或已结束会话均可，不返回当前尚未保存轮次
- **请求**：session，路径/string/必填，32 位小写十六进制；来源为保存的 rtc 响应 session；无 query、无 Body
- **范围**：最新最多 30 个 JSON 文件，按文件修改时间倒序；不是按 turn 字符串排序，无分页/limit/offset 参数
- **响应**：200 数组；不存在目录或尚无记录返回 []；各项仅三个字段如下

| 字段 | 类型/来源 | 含义与后续用法 |
| --- | --- | --- |
| turn | string，保存的 JSON 中读取；异常文件缺字段可能 null | 轮次 ID，代入 /turns/{turn}；正常为 32 位十六进制 |
| status | string，从已保存快照读取 | complete/failed/cancelled 等保存时状态，不是实时状态 |
| started_utc_ms | integer，从已保存快照读取；缺字段可 null | 本轮开始 Unix 毫秒时间，不是排序实际使用的文件 mtime |

示例：`[{"turn":"fedcba9876543210fedcba9876543210","status":"complete","started_utc_ms":1796500000000}]`。ID 非法 404；损坏 JSON/文件读失败可能 500，没有自动忽略坏文件的保证。实现：`__main__.py:turn_list`。

#### GET /api/sessions/{session}/turns/{turn}：下载单轮诊断 JSON

- **功能/时机**：trace.saved_turn 指向目标轮次或 turns 列表中已有目标后下载；可以在会话结束后使用
- **请求**：无 query、无 Body；两个路径参数分别定义如下

| 参数 | 类型/范围 | 来源与意义 |
| --- | --- | --- |
| session | string，必填，正则 [0-9a-f]{32} | rtc 返回并保存的会话 ID，选择数据目录 |
| turn | string，必填，正则 [0-9a-f]{32} | start/trace 的当前 turn，或 saved_turn/turns[].turn；选择该目录下的轮次文件 |

响应为 FileResponse，文件名 `<turn>.json`，Content-Disposition=attachment；文件内容为基础轮次快照，**没有** live 预览和会话附加字段。Media type 由框架文件类型推断，调用方按 JSON 解析 UTF-8 内容。404 包括 ID 非法/文件未保存/不存在；trace 中 status 已 complete 时文件也可能尚未写完，应以 saved_turn 或 turns 为准。实现：`__main__.py:export_turn`、`Trace.save`。

#### GET /api/sessions/{session}/capture：查询会话诊断 ZIP 是否可下载

- **功能/时机**：下载 ZIP 前查询；不会开始抓包、不会打包、不会关闭连接
- **请求**：session，路径/string/必填/[0-9a-f]{32}，来自当前或历史 rtc 响应；无 query、无 Body
- **响应**：200 JSON，四项均为服务端计算的 boolean，无 null

| 字段 | 计算来源 | 意义/取值关系 |
| --- | --- | --- |
| active | 当前 sessions 中存在该对象且 not closed | true 时应先断开；不是浏览器 ICE 状态的同义词 |
| pending | capture_writers 仍能找到 writer，且其 thread.is_alive() | true 表示后台诊断写入未收尾，不代表轮次模型任务是否 busy |
| available | bool(允许文件列表) and not active and not pending | true 才可下载；无文件即使已断开也始终 false |
| capture | 白名单文件中是否包含 rtc/media.pcapng | 表示文件存在，不保证有媒体包、无丢记录或未截断，须看 manifest |

已结束且仅有轮次 JSON 时可为 `{"active":false,"pending":false,"available":true,"capture":false}`。合法但不存在的 session 返回四项 false，**不是 404**；格式非法才 404。pending/active 下降后仍无文件应停止盲目重试并报告无数据。实现：`__main__.py:capture_status/session_files`。

#### GET /api/sessions/{session}/capture.zip：下载整个会话诊断包

- **功能/时机**：会话已关闭、后台 writer 已结束且有可下载文件时调用；读取并打包文件，不执行媒体推理
- **请求**：session，路径/string/必填/[0-9a-f]{32}，来自 rtc；无 query、无 Body
- **响应**：200 application/zip；Content-Length 为打包后字节数；Content-Disposition 文件名 studio-<session>.zip；HTTP 分块写出每次最多 256 KiB，不表示模型流式输出
- **包内容**：rtc/media.pcapng、offer.sdp、answer.sdp、signaling.jsonl、manifest.json 中已有的白名单文件，以及 turns/<turn>.json；不保证五类 RTC 文件齐全，不包含任意服务器目录文件
- **错误**：409“请先断开会话，等待诊断保存完成后下载”；404 ID 非法或“该会话暂无已保存的诊断文件”；文件/压缩异常可能 500
- **重试**：409 后查询 capture；404 无文件时不要当作抓包仍在生成。取消下载会清理临时 ZIP
- **实现**：`__main__.py:export_session`；包内字段详见诊断字典

#### Demo 页面与示例音频

`GET /` 、`GET /static/studio.css` 与 `GET /static/client.js` 加载页面、样式与脚本。`GET /samples/direct.mp3` 与 `GET /samples/conversation.mp3` 返回内置示例录音，不创建会话。`GET /api/demo` 返回模式切换是否启用以及可选 TTS 引擎 ID。

## 3. 替换或直接调用模型服务

这是当前 Studio 适配器实际需要的契约。FunASR 采用外部服务，本仓库没有实现其全部服务端 API；下文只描述 Studio 发送与消费的字段。模型服务不继承 Studio 的 Origin 检查和 Caddy 认证。

### 3.0 模型请求与响应参数来源

这些参数由 Studio 的 [ASR 客户端](../services/studio/providers/asr_client.py) 构造；业务客户端不需要从 start 请求提交模型参数。

| 接口/参数 | 参数来源 | 谁继续使用 |
| --- | --- | --- |
| ASR_URL / LLM_BASE_URL / TTS_URL / RENDER_URL | 部署方配置环境变量，经 Settings.load() 读取；Compose 可注入/覆盖 | ModelClients 构造连接地址 |
| ASR mode / wav_format | recognize() 固定为 2pass / pcm | FunASR 选择处理模式与输入格式 |
| ASR wav_name | 当前 Trace.identifier，即 turn ID | FunASR 标记本轮音频；不是 session ID |
| ASR audio_fs | recognize() 固定 16000；Session 已将输入重采样到此值 | FunASR 解释 PCM |
| ASR chunk_size / chunk_interval / itn | recognize() 固定 [5,10,5] / 10 / false | FunASR 的分块与文本处理选项 |
| ASR is_speaking / is_end | 开始仅发送 is_speaking=true，不带 is_end；Turn.audio 消费到 None 后发送 is_speaking=false / is_end=true | 通知 FunASR 收音结束 |
| ASR 二进制 Body | 浏览器麦克风经 WebRTC 解码、Session 重采样和 Turn.audio 队列得到 | FunASR 识别 |
| ASR 响应 text / mode / is_final / is_end / error | FunASR 生成 | Studio 区分预览/离线段/结束/错误，拼接离线 text 作为 LLM 输入 |
| LLM Authorization | Settings 从挂载密钥目录的 qwen_api_key 文件读取 llm_key；非空才附加 Bearer | 上游 LLM 鉴权 |
| LLM model | Settings.llm_model，来自 LLM_MODEL | 上游选择模型 |
| LLM stream / max_tokens | _reply_chunks() 固定 true / 120 | 上游选择 SSE 并限制输出，本地 Qwen 还会压至最多 32 |
| messages[0].role / content | 适配器固定 system / “请用简短、自然的中文回答。” | 上游系统提示 |
| messages[1].role / content | role 固定 user，content 是 recognize() 返回的 ASR 离线终稿 | 上游本轮用户输入 |
| SSE choices[0].delta.content / error / [DONE] | LLM 服务生成增量、错误和结束标记 | Studio 拼成 reply 或切成 sentence；不由客户端填写 |
| TTS tts_text | 普通/渲染模式为完整 reply；分句模式为句子队列消费的 sentence | TTS 合成文本 |
| TTS spk_id | Settings.tts_speaker，来自 TTS_SPEAKER | TTS 校验音色集合，不能由 ASR 文本推导 |
| TTS PCM 响应 | TTS 引擎推理，公共层转换成 22050 Hz mono s16le | Studio 按 Settings.tts_sample_rate 播放，或包装 WAV |
| Renderer Content-Type | ModelClients.renderer.render() 固定 audio/wav | Renderer 校验请求格式 |
| Renderer WAV Body | render() 用整轮 TTS PCM 包装；声道 1、样本宽 2，采样率来自 TTS_SAMPLE_RATE | Renderer 生成口型视频 |
| Content-Length | 当前 Studio 的 HTTP 客户端按已序列化 JSON/WAV 字节长度生成；直接调用方须提供正确长度 | 本地 Qwen/Renderer 校验大小，不是音频时长或字符数 |
| Renderer MP4 响应 | 渲染运行时根据 WAV、部署的权重与形象素材生成 | Studio 解码为 RenderedVideo |
| 各模型 healthz 字段 | 各自服务的处理函数生成；engine/sample_rate/model 来自服务常量或配置 | 运维或集成方检查服务状态 |

直接绕过 Studio 调用模型时，调用方自行提供文本、音色或 WAV，但仍须满足各节协议；此时没有由 Studio 自动创建的 session/turn，也不会自动回传 WebRTC。

### 3.1 ASR：WebSocket 2pass

连接 ASR_URL（正式 Compose 默认 ws://127.0.0.1:11095；Demo 内部 ws://funasr:10095），每轮新连接。开始消息：

```json
{"mode":"2pass","wav_name":"<turn>","is_speaking":true,"wav_format":"pcm","audio_fs":16000,"chunk_size":[5,10,5],"chunk_interval":10,"itn":false}
```

mode/wav_format 为固定字符串；wav_name 为轮次 ID；audio_fs 为采样率整数；chunk_size 为三整数数组，chunk_interval 为整数协议参数，itn 为布尔值。随后发送二进制 mono s16le PCM，无 WAV 头；结束发送：

```json
{"is_speaking":false,"is_end":true}
```

响应为文本 JSON：text 为识别字符串；mode=2pass-online 表示预览，2pass-offline 表示离线段；error 非空判失败。停止发送后，is_final 为真且（is_end 为真或 mode 不是 2pass-online）才视为终结；最终必须已有离线段，否则 asr_no_speech。离线段拼接作为 LLM 输入，在线预览不直接提交。发送任务消费到队列中的 None 并发完剩余 PCM 后开始 8 秒超时（包含发送结束 JSON），队列尚有积压时不等同于 stop 的 HTTP 返回时刻；单条接收消息上限 256 KiB。

### 3.2 LLM：HTTP JSON + SSE

POST {LLM_BASE_URL}/chat/completions，Content-Type: application/json；配置密钥时附 Authorization: Bearer <key>。BASE_URL 应包含需要的 /v1 前缀，不应包含 /chat/completions。

```json
{"model":"qwen-plus","stream":true,"max_tokens":120,"messages":[{"role":"system","content":"请用简短、自然的中文回答。"},{"role":"user","content":"<本轮 ASR 终稿>"}]}
```

model 来自 LLM_MODEL；stream 固定 true，max_tokens 固定 120；messages 当前仅含系统提示和本轮用户文本，不自动携带历史对话。

响应须为按行输出的 SSE，非 data 行忽略：
```text
data: {"choices":[{"delta":{"content":"你好"}}]}

data: [DONE]

```

解析 choices[0].delta.content；error 非空判失败，完全没有非空白文本判 llm_empty_response。不支持以非流式 JSON 响应替代 SSE。

自带 [Qwen 服务](../services/qwen/server.py) 只提供 GET /healthz 和 POST /v1/chat/completions：
- model 必须为 qwen2.5-0.5b-instruct，stream 必须为真值
- messages 必须为非空数组；每项 role 为 system/user/assistant，content 为字符串
- 请求必须有 Content-Length，范围 1–16384 字节；max_tokens 转为整数后限制在 1–32，默认 32
- 首项为 system 时追加“单句、二十汉字内”的提示；单次推理并发 1，忙时 503 {"error":"busy"}
- 校验失败 400 invalid_request；路径不存在 404 not_found；SSE 内错误为 model_generate_failed 或 model_timeout
- 这是项目当前实现的子集，没有提供模型列表、非流式聊天等完整兼容接口

### 3.3 TTS：表单 → 裸 PCM

POST {TTS_URL}/inference_sft，application/x-www-form-urlencoded（共享实现也通过 request.post() 读取表单）。三个自带引擎使用同一契约：

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | --- | --- |
| tts_text | string | 是 | 去首尾空白后 1–240 字符 |
| spk_id | string | 是 | 必须在引擎允许集合内，见下表 |

| 引擎 | 允许 spk_id | 当前配置含义 |
| --- | --- | --- |
| MeloTTS | ZH | 固定中文音色 |
| MOSS | ZH、MOSS_VOICE 的值 | 默认 Junhao，两个标识指向配置的同一音色 |
| Kokoro | ZH、KOKORO_VOICE 的值 | 默认 zf_001，两个标识指向配置的同一音色 |

成功为 application/octet-stream：22050 Hz、单声道、16 位有符号小端 PCM，无 WAV 头。请求体上限 16 KiB；参数非法 400，受支持的合成异常映射为 422，其余异常可能为 500。GET /healthz 返回 ready、engine、sample_rate 和引擎附加字段，不返回完整音色清单。

Studio 按 TTS_SAMPLE_RATE 解释响应，不自动读取音频头或重采样；必须与引擎一致。Studio 拒绝空或奇数字节音频，按 STUDIO_TTS_MAX_AUDIO_SECONDS 限总字节（默认 15 秒，配置范围 1–60）；该限制按每次请求计算，分句总时长不等同于单次上限。

```bash
curl -fS http://127.0.0.1:15000/inference_sft \
  --data-urlencode 'tts_text=你好，欢迎使用' \
  --data-urlencode 'spk_id=ZH' -o reply.pcm
# 裸 PCM 试听
ffplay -f s16le -ar 22050 -ac 1 reply.pcm
```

### 3.4 Renderer：WAV → MP4（可选）

POST {RENDER_URL}/render，Content-Type: audio/wav，带 Content-Length，Body 为完整 WAV。Studio 包装单声道、16 位 PCM，采样率为 TTS_SAMPLE_RATE。服务端要求 44–2000000 字节，音频非空且不超过 15 秒；成功返回 video/mp4，最多 32 MiB。Studio 解码帧率需在 1–60 内，统一转 480×270 yuv420p；自带 Renderer 请求运行时输出 25 fps。

| HTTP 状态 | error 值 | 原因 |
| --- | --- | --- |
| 400 | invalid_length | Content-Length 非法 |
| 413 | invalid_audio_size | WAV 字节数超范围 |
| 415 | expected_wav | Content-Type 不匹配 |
| 422 | invalid_wav / invalid_pcm | WAV 解析失败或音频格式/时长不符 |
| 503 | renderer_unavailable / runtime_start_failed | 未就绪、推理忙或子进程启动失败 |
| 504 | render_timeout | 推理超过 60 秒 |
| 502 | render_failed | 进程失败、视频缺失或大小异常 |
| 404 | not_found | 路径不存在 |

GET /healthz 返回 {"ready":true/false}，状态分别为 200/503。实际推理并发 1；必须准备授权运行时、权重、形象素材与 ffmpeg。Studio 等完整视频后才播放，没有分段渲染协议。

```bash
curl -fS http://127.0.0.1:18081/render -H 'Content-Type: audio/wav' \
  --data-binary @reply.wav -o reply.mp4
```

## 4. 对接配置速查

| 配置 | 用途与取值 |
| --- | --- |
| STUDIO_PORT / STUDIO_ORIGIN | 监听端口与允许的页面来源；远程入口须与代理配置一致 |
| ASR_URL | 完整 WebSocket URL |
| LLM_BASE_URL / LLM_MODEL | API 根地址与模型名 |
| secrets/qwen_api_key | 挂载到 Studio 密钥目录的 LLM 凭据文件，不通过浏览器传入 |
| TTS_URL / TTS_SPEAKER / TTS_SAMPLE_RATE | 服务根地址、spk_id、实际裸 PCM 采样率 |
| RENDER_URL | 空为内置视频；非空追加 /render |
| TURN_URL | 浏览器可达的 TURN URI |
| STUDIO_SERVER_TURN_URL | 未设置复用 TURN_URL；显式空值禁用服务端 TURN |
| secrets/turn_secret | 与 coturn 一致的共享密钥，用于签发临时凭据 |
| STUDIO_ICE_RELAY_ONLY | 1 强制浏览器 relay，要求配置 TURN_URL |
| STUDIO_TTS_SENTENCE_STREAMING | 1 启用分句，且要求 RENDER_URL 为空 |
| STUDIO_TTS_MAX_AUDIO_SECONDS | 单次 TTS 接收限制，1–60，代码默认 15 |
| STUDIO_TTS_CACHE_SIZE | 0–32，0 关闭 |
| STUDIO_RTC_DIAGNOSTICS | 1 开启明文媒体与信令诊断，默认关闭 |

本表是程序配置能力，不保证每项都已由 Compose 透传。直接启动 Settings.load() 默认 TTS_SPEAKER 为“中文女”，与自带 MeloTTS 所需 ZH 不符；正式 Compose 和 Demo 均显式使用 ZH。分句/FEC 的代码默认与 Compose 默认也有差异，部署应按 [README](../README.md#正式部署的分句流水配置) 与实际文件组合确认。

## 头像制作与选择

先按[部署说明](../README.md#docker-头像制作)准备权重。以下命令从 Studio 入口上传，使用实际端口和本机素材路径替换示例。每次上传会创建一个新头像。

```bash
base=http://127.0.0.1:29500
curl -fsS "$base/api/avatars"
curl --fail-with-body -F 'name=照片头像' -F 'media=@/path/to/portrait.jpg' "$base/api/avatars"
curl --fail-with-body -F 'name=视频头像' -F 'media=@/path/to/clip.mp4' "$base/api/avatars"
```

- GET 返回 `avatars` 列表和 `upload` 开关。POST 使用 multipart/form-data，名称为 1 至 40 个可显示字符，成功返回 HTTP 201 及 `id`、`name`。
- 支持 JPG、PNG、MP4、MOV、WebM。包含表单开销的请求体必须小于 32 MB，视频不超过 10 秒。一次只制作一个头像，制作中或库满时返回 409。
- 建连时将返回的 `id` 填入 `POST /api/rtc` 的 `avatar` 字段，SDP 需包含视频轨。直驱和流式对话均可使用。切换头像需要重新建连。

## 5. 对接验收建议

先确认健康检查、Origin/认证和 ICE，再验证真实音频经 ASR → LLM → TTS → WebRTC 回传；健康检查成功不能替代完整链路验收。覆盖手动或自动分轮、空语音、上游失败、结束后下载和主动断开。更换引擎须核对采样率/音色/长度限制，更换浏览器或升级 aiortc 须核对实际 SDP 和媒体收发。已有脚本见 [测试说明](testing.md)。
