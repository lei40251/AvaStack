# 第 15 课｜API 与浏览器建连

> 目标：利用前端背景阅读 aiohttp 的服务端代码，理解 JSON、类型检查、HTTP 错误与 offer/answer 的调用链。

## 一、与 JS/TS 的关键差异

| JS/TS | Python/aiohttp |
| --- | --- |
| fetch 发起客户端请求 | aiohttp ClientSession 是客户端；web.Request 是服务端收到的请求 |
| JSON.stringify 与 JSON.parse | json.dumps 返回字符串，json.loads 解析为 Python 对象；web.json_response 生成 HTTP 响应 |
| TS interface 只描述类型 | TypedDict 描述字典字段类型，默认运行时仍是普通 dict |
| undefined 在 JSON 对象属性中通常被省略 | None 编码为 null；字段缺失和存在但为 None 可区分 |
| fetch 遇到 4xx/5xx 通常仍返回 Response | web.HTTPBadRequest 等是服务端可抛出的 HTTP 异常；客户端仍要检查响应状态 |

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

## 二、路由与处理函数

路由描述 HTTP 方法和路径到 handler 的映射，aiohttp 的异步 handler 接收 request，返回 web.Response 或抛出 HTTPException。request.match_info 读取路径参数，await request.json() 读取并解析请求体。中间件可在调用 handler 之前或之后处理请求、响应。

[app.py](../../services/studio/api/app.py) 的 create_app(settings) 创建 StudioApp、应用 middleware、注册 cleanup_ctx 和路由。

- GET /healthz 由 health() 返回 {"ready": True}。
- GET /api/ice 由 ice() 返回浏览器连接的 ICE 配置。
- POST /api/rtc 由 WebRTCAPI.offer() 创建会话及协商。
- POST /api/sessions/{session}/start、stop 管理手动录音；DELETE 路径回收会话。
- StudioApp.protect 对 /api/ 的 Origin 进行项目规定的校验，并设置 Cache-Control: no-store；不应把它当成完整鉴权方案。

## 三、TypedDict 与运行时验证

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

输出包含默认 conversation 的字典，然后 invalid offer。示例仅验证基础数据形状，完整 SDP 的结构和语义由后续解析器检查。TypedDict 是静态类型声明，直接调用 TypedDict 构造的字典仍不会自动检查字段。

## 四、浏览器和服务端真实调用链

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
6. 出错时检查实际 except 分支，追踪 session 的回收；成功后浏览器和后端继续通过媒体连接传输，HTTP offer 请求本身不承载持续麦克风帧。

```text
浏览器 local offer → POST /api/rtc
                    → protect → offer → SessionManager.create
                    → aiortc RTCPeerConnection
浏览器 remote answer ← HTTP JSON ← createAnswer / setLocalDescription
音视频 ↔ 媒体轨 ↔ Session
```

SDP 是媒体协商描述，ICE 用于建立网络可达路径；深入传输在第 19 课完成。将前端状态事件与 Python handler 的一次 HTTP 请求生命周期区分开。

## 五、局部 API 测试（无需模型）

下例使用本地 aiohttp TestServer 模拟一个精简验证入口。先保存为独立脚本，使用已装 aiohttp 的项目环境执行。

```python
import asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

async def offer(request):
    body = await request.json()
    if not isinstance(body, dict) or body.get("type") != "offer":
        raise web.HTTPBadRequest(text="invalid offer")
    if not isinstance(body.get("sdp"), str):
        raise web.HTTPBadRequest(text="invalid sdp")
    return web.json_response({"accepted": True})

async def main():
    app = web.Application()
    app.router.add_post("/offer", offer)
    async with TestClient(TestServer(app)) as client:
        good = await client.post("/offer", json={"type": "offer", "sdp": "v=0"})
        bad = await client.post("/offer", json={"type": "offer", "sdp": None})
        print(good.status, await good.json())
        print(bad.status, await bad.text())

asyncio.run(main())
```

预期 200 {'accepted': True}、400 invalid sdp。测试仅启动临时本地服务器，不创建真实 RTC 连接。增加一个错误 JSON 类型的测试，然后阅读真实 offer 的 400、503 分支，比较验证边界。

## 六、验收

- [ ] 能解释 JSON 缺失键与 null、TypedDict 与运行时验证的差异。
- [ ] 能追踪 /api/rtc 从浏览器到 handler、session、answer 的实际路径。
- [ ] 能编写模拟 API 错误路径测试，说明 HTTP 与媒体轨的不同职责。
- [ ] 能根据 400、503 或连接失败症状定位检查的模块。

下一课：session 与对话打断。
