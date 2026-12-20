# 第 15 课｜API 与浏览器建连

> 目标：利用前端背景阅读 aiohttp 的服务端代码，理解 JSON、类型检查、HTTP 错误与 offer/answer 的调用链。

## 一、路由与处理函数

路由描述 HTTP 方法和路径到 handler 的映射，aiohttp 的异步 handler 接收 request，返回 web.Response 或抛出 HTTPException。request.match_info 读取路径参数，await request.json() 读取并解析请求体。中间件可在调用 handler 之前或之后处理请求、响应。前端熟悉的 fetch 发起客户端请求，在 aiohttp 里客户端对应 ClientSession，web.Request 则是服务端收到的请求，读写方向要分清。另外，fetch 遇到 4xx/5xx 通常仍返回 Response，需要自己判断状态；web.HTTPBadRequest 等是服务端可抛出的 HTTP 异常，客户端拿到响应后仍要检查响应状态。

[app.py](../../services/studio/api/app.py) 的 create_app(settings) 创建 StudioApp、应用 middleware、注册 cleanup_ctx 和路由。

- GET /healthz 由 health() 返回 {"ready": True}。
- GET /api/ice 由 ice() 返回浏览器连接的 ICE 配置。
- POST /api/rtc 由 WebRTCAPI.offer() 创建会话及协商。
- FunASR 自动分段创建和提交轮次；DELETE /api/sessions/{session} 回收会话。
- StudioApp.protect 对 /api/ 的 Origin 进行项目规定的校验，并设置 Cache-Control: no-store；不应把它当成完整鉴权方案。

## 二、TypedDict 与运行时验证

前端用 JSON.stringify 与 JSON.parse 在数据对象和字符串之间转换，Python 这边 json.dumps 返回字符串，json.loads 解析成 Python 对象，web.json_response 则直接生成 HTTP 响应。两者对"缺省"的处理不同：JS 对象里 undefined 属性在序列化时通常被省略，Python 的 None 会编码成 null，而且字段缺失和字段存在但为 None 是可以区分的。例如：

```javascript
const body = {type: 'offer', sdp: null, mode: undefined}
console.log(JSON.stringify(body))
```

```python
import json

body = {"type": "offer", "sdp": None}
print(json.dumps(body, separators=(",", ":")))
print("mode" in body, "sdp" in body)
```

两边 JSON 都是 {"type":"offer","sdp":null}。Python 中显式写 mode: None 会输出 null；不写该键才表示缺失。TS 与 TypedDict 都不能代替对网络数据的运行时验证。

**示例：后端逐步验证 JSON 请求**（[services/studio/api/webrtc.py](../../services/studio/api/webrtc.py#L39-L63)）

```python
async def offer(self, request):
    body = await request.json()
    if not isinstance(body, dict) or body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
        raise web.HTTPBadRequest(text="SDP offer 无效")
    mode = body.get("mode", "conversation")
    if mode not in ("conversation", "direct"):
        raise web.HTTPBadRequest(text="会话模式无效")
    direct = mode == "direct"
    if not direct and "auto" in body and body["auto"] is not True:
        raise web.HTTPBadRequest(text="手动录音已移除，请使用自动对话")
    if direct and not self.settings.direct_render_url:
        raise web.HTTPServiceUnavailable(text="原声直驱未配置")
    engine = "melo" if direct else body.get("tts_engine", "melo")
    if not isinstance(engine, str) or engine not in self.tts_providers:
        raise web.HTTPBadRequest(text="语音引擎不可用")
    providers = self.tts_providers[engine]
    session_settings = providers.settings
    avatar = body.get("avatar", "")
    if not isinstance(avatar, str) or (avatar and not re.fullmatch(r"[0-9a-f]{32}", avatar)):
        raise web.HTTPBadRequest(text="头像标识无效")
```

`await request.json()` 得到运行时值，第一层校验确保它是字典，type 为 offer 且 sdp 为字符串；随后校验业务模式、旧客户端的 auto 兼容字段、引擎及头像字段。通过字典取到 providers 及其 settings，为会话配置选择实际引擎。传入 `[]` 会在第一层 isinstance 被拒绝，`{"type":"answer","sdp":"x"}` 因 type 不符在下一行被拒绝，合法结构但未知引擎则在引擎校验分支被拒绝。这里 `body["auto"] is not True` 是严格的布尔值判断：对话请求可以省略 auto 或兼容旧客户端的 true，false 与数值 1 均被拒绝。对话固定使用 FunASR 自动分段，旧手动录音 start/stop 路由已移除。

若用 TypedDict 为前端传来的数据形状增加静态约束，可将上面真实入口的前三项校验表达为以下课程练习。TypedDict 和 TS interface 一样只描述类型，默认运行时仍是普通 dict，无法替代项目已有的运行时校验。

```python
from typing import TypedDict, NotRequired

class Offer(TypedDict):
    type: str
    sdp: str
    mode: NotRequired[str]

def parse_offer(value: object) -> Offer:
    if not isinstance(value, dict):
        raise ValueError("offer must be an object")
    if value.get("type") != "offer" or not isinstance(value.get("sdp"), str):
        raise ValueError("invalid offer")
    mode = value.get("mode", "conversation")
    if mode not in ("conversation", "direct"):
        raise ValueError("invalid mode")
    return {"type": value["type"], "sdp": value["sdp"], "mode": mode}

print(parse_offer({"type": "offer", "sdp": "v=0"}))
try:
    parse_offer({"type": "offer", "sdp": None})
except ValueError as error:
    print(error)
```

输出包含默认 conversation 的字典，然后 invalid offer。示例仅验证基础数据形状，完整 SDP 的结构和语义由后续解析器检查。直接调用 TypedDict 构造的字典仍不会自动检查字段。

## 三、浏览器和服务端真实调用链

**示例：浏览器实际请求与后端显式校验**（[services/studio/web/client.js](../../services/studio/web/client.js#L542-L568)）

```javascript
await current.setLocalDescription(await current.createOffer());
await gatherIce(current);
const {type, sdp} = current.localDescription;
const uplinkLoss = {
    mode: el("uplink-loss-mode").value,
    target: el("loss-target").value,
    percent: Number(el("uplink-loss-percent").value),
    burst_length: Number(el("uplink-loss-burst").value)
}
const repairMode = el("rtp-repair").value
const rtpRepair = {video_fec: repairMode, audio_red: repairMode !== "off", twcc: repairMode !== "off"}
const answer = await request("/api/rtc", "POST", {type, sdp,
    mode: isDirectMode ? "direct" : "conversation", uplink_loss: uplinkLoss, rtp_repair: rtpRepair,
    tts_engine: ttsOptions.querySelector(":checked").value,
    avatar: avatarPanel.hidden ? "" : avatarSelect.value})
call.sessionId = answer.session;
remember(call.sessionId);
showCaptureSessions()
el("capture-sessions").value = call.sessionId
updateCapture()
await current.setRemoteDescription({type: answer.type, sdp: answer.sdp});
```

浏览器创建 offer 并收集 ICE 候选，把本地 type、SDP 以及模式、语音引擎、头像等参数 POST 给 `/api/rtc`。服务器返回 session ID 和 SDP answer，客户端用它设置远端描述。这是前端代码到 Python 路由的真实入口。带着这个问题读下去：在 app.py 里 POST `/api/rtc` 绑定到哪里，追入 `WebRTCAPI.offer()` 后，错误的 type 会在哪一步被挡下。

阅读 [client.js](../../services/studio/web/client.js) 的建连部分：
1. 调用 /api/ice 后创建 RTCPeerConnection，添加麦克风音频轨与接收视频的 transceiver。
2. createOffer()，setLocalDescription()，等待 gatherIce 后将 type、sdp、mode、tts_engine 等 POST 到 /api/rtc。
3. 保存返回的 session 标识，调用 setRemoteDescription(answer)。

打开 [webrtc.py](../../services/studio/api/webrtc.py) 的 offer(request)：
1. await request.json()，验证 offer 类型、SDP 字符串、模式、引擎等。
2. SessionDescription.parse 解析媒体，必须有音频；直驱或指定头像有进一步视频要求。
3. SessionManager.create 注入 WebRTCConnection（会话满时返回 HTTP 503）。
4. 注册 track 与 connectionstatechange 处理函数；音频轨进入 session.attach(track)。
5. setRemoteDescription 处理 offer，安装媒体策略与输出轨，createAnswer / setLocalDescription，返回 session、type、sdp 等。
6. 出错时检查实际 except 分支，追踪 session 的回收；成功后浏览器和后端继续通过媒体连接传输，HTTP offer 请求本身不承载持续麦克风帧。对话会话的 attach() 会启动会话级 FunASR，后续说话与停顿由分段事件自动控制；前端通过 GET trace 读取字幕和状态。直驱模式无需 ASR，持续向 Renderer 送音。

```text
浏览器 local offer → POST /api/rtc
                    → protect → offer → SessionManager.create
                    → aiortc RTCPeerConnection
浏览器 remote answer ← HTTP JSON ← createAnswer / setLocalDescription
音视频 ↔ 媒体轨 ↔ Session
```

SDP 是媒体协商描述，ICE 用于建立网络可达路径；深入传输在第 19 课完成。将前端状态事件与 Python handler 的一次 HTTP 请求生命周期区分开。

## 四、局部 API 测试（无需模型）

项目测试直接调用真实 /api/rtc 路由（[test_session_manager.py](../../tests/unit/test_session_manager.py#L115-L134)）

```python
async def test_negotiation_failure_releases_capacity(self):
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    self.addAsyncCleanup(pc.close)
    pc.addTrack(AudioStreamTrack())
    await pc.setLocalDescription(await pc.createOffer())
    offer = {"type": "offer", "sdp": pc.localDescription.sdp}
    async with TestClient(TestServer(create_app(replace(self.settings, max_sessions=1)))) as client:
        # 远端描述和采集任务已安装，模拟应答阶段失败。
        with patch.object(RTCPeerConnection, "createAnswer", side_effect=web.HTTPBadRequest()):
            self.assertEqual((await client.post("/api/rtc", json=offer)).status, 400)
        response = await client.post("/api/rtc", json=offer)
        self.assertEqual(response.status, 200, await response.text())
        answer = await response.json()
        await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
        async with asyncio.timeout(5):
            await pc.getReceivers()[0].track.recv()
            await pc.close()
            url = "/api/sessions/" + answer["session"] + "/trace"
            while (await client.get(url)).status != 404:
                await asyncio.sleep(0.02)
```

TestServer 启动实际 create_app()；RTCPeerConnection 生成有效 offer。通过 patch 模拟 answer 创建失败并断言 HTTP 400，第二次真实协商应得到 200，随后读取媒体轨，关闭连接，轮询诊断接口直到 404。由于最大会话数为 1，若第一次失败未释放容量，第二次便无法通过。

在项目兼容环境（见第 14 课）运行：

```bash
PYTHONPATH=services:tests/unit python -m unittest test_session_manager.SessionManagerTests.test_negotiation_failure_releases_capacity
```

练习：沿用其中的 TestClient，增加错误 type 或 sdp=None 的请求，参照本课前面的 offer 校验断言状态为 400。可以留意失败发生在会话创建之前还是之后。

## 五、验收

- [ ] 能解释 JSON 缺失键与 null、TypedDict 与运行时验证的差异。
- [ ] 能追踪 /api/rtc 从浏览器到 handler、session、answer 的实际路径。
- [ ] 能利用实际 API 入口编写错误路径测试，说明 HTTP 与媒体轨的不同职责。
- [ ] 能根据 400、503 或连接失败症状定位检查的模块。

下一课：session 与对话打断。
