# 第 20 课｜SIP 电话接入

> 目标：理解 SIP 信令和 RTP 音视频复用 Studio 会话的方式，比较 WebRTC/SIP 接入及资源清理。无需 PJSUA2 或真实电话即可完成主要 Python 练习。

## 一、电话信令与媒体

SIP 负责建立、修改或结束会话。一个典型已接听来电交互：

```text
对端                    Studio SIP
INVITE + SDP offer  ──→   来电校验、创建会话、选媒体
200 OK + SDP answer ←──   接受
ACK                 ──→   已确认
RTP/RTCP            ↔     媒体收发
BYE                 ──→   释放会话和媒体
200 OK              ←──
```

这里是典型简化流程；临时响应、协商方式、事务和异常可能有变化。SDP 描述媒体地址、端口、编码等；确认信令与网络媒体连接是不同阶段。项目使用 PJSUA2 处理可选 SIP 信令，并在 Python 媒体层接入 RTP/RTCP。实际安全配置和允许范围应以 docs/sip-plan.md 和当前实现为准。

## 二、来电、确认与回收的状态流转

**示例：来电的确认与断开如何控制会话任务**（[services/studio/sip/signaling.py](../../services/studio/sip/signaling.py#L34-L50)）

```python
def onCallState(self, prm):
    state = self.getInfo().state
    self.connected = state == pj.PJSIP_INV_STATE_CONFIRMED
    if state == pj.PJSIP_INV_STATE_DISCONNECTED:
        self.ended = True
        self.owner.calls.discard(self)
        if self.session and not self.session.closed:
            asyncio.create_task(self.owner.sessions.close(self.session.id))
    elif self.connected and self.session and not self.session.closed:
        for stream in self.media:
            if stream.task is None:
                stream.task = asyncio.create_task(stream.run(self.session))
                stream.task.add_done_callback(self.media_done)
```

SIP 回调先读取 PJSUA2 呼叫状态。断开时移除呼叫对象并调度 SessionManager.close；确认状态且会话有效时，为每个未启动的媒体流创建 run 任务，并注册完成回调。信令确认后才启动 RTP 媒体任务。如果状态回调重复通知 CONFIRMED，靠 stream.task is None 这个条件保证不会重复启动同一个媒体任务。

这里有一个前端容易忽略的差异：在 JS 里，事件回调中调用 async 函数会立即执行到第一个 await，函数体往往马上跑起来；Python 的同步回调如果只是调用 async def，只会得到一个协程对象，并不会执行。若回调发生在当前事件循环线程，可以用 asyncio.create_task 调度；若来自其他线程，则要通过 loop.call_soon_threadsafe 或 run_coroutine_threadsafe 交给正确的循环，不能直接假定存在 running loop。下面这组代码对比了两种行为：

```javascript
async function connect() {
  console.log('async work')
}
function onEvent() {
  connect()
  console.log('event returned')
}
onEvent()
```

```python
import asyncio

async def connect():
    print("async work")

async def main():
    def on_event():
        task = asyncio.create_task(connect())
        print("event returned")
        return task

    await on_event()

asyncio.run(main())
```

JS 输出 async work、event returned；Python 默认调度下输出 event returned、async work。如果 Python 同步回调直接写 connect() 且不等待或调度，协程不会运行。这正是 SIP 库的同步事件函数需要显式开启或回收媒体任务的原因。

打开 [sip/signaling.py](../../services/studio/sip/signaling.py)。

- SipEndpoint.start() 设置 pjsua2 的配置、UDP 传输、账号和回调；当前实现设置 threadCnt=0、mainThreadOnly=True，poll() 在 asyncio 循环内周期调用 libHandleEvents(0)。因此同步回调能够在运行循环中 create_task。
- Trunk.onIncomingCall() 创建 SipCall，按项目设置校验对端、accepting 状态、解析 SDP、选择音频和可选视频。创建会话时通过 owner.sessions.create(lambda: call, owner.providers, settings, ...) 注入 SipCall 作为连接；选择或资源失败时返回相应 SIP 状态。
- SipCall.onCallSdpCreated() 处理媒体 SDP answer；onCallState() 在 confirmed 时调度 SipMedia.run(session)，断开时安排关闭 session。
- 媒体任务失败时 media_done() 可以触发会话回收。SipCall.close() 等待各媒体关闭，再清空引用，必要时 hangup。应用关闭时 SipEndpoint.stop() 停止轮询、释放账号与 PJLIB 资源。

SIP 来电容量使用同一个 SessionManager，与 WebRTC 并不是独立的业务系统。SIP 与 WebRTC 对话都在音频轨接入时启动 FunASR 长连接，由分段事件建立 Turn，因此两种接入共享后续识别、语音打断和回复处理。可选依赖只在配置启用 SIP 时导入；学习时先通过阅读源码和替身了解接口，不需要安装或启用 SIP 服务。

## 三、SipMedia 的音频与视频

**示例：SIP 媒体的任务组与实际清理**（[services/studio/sip/media.py](../../services/studio/sip/media.py#L273-L308)）

```python
async def run(self, session):
    rate = SAMPLE_RATE if session.reply_stream else session.settings.tts_sample_rate
    track = StudioTrack(session, self.kind, rate)
    if self.kind == "video":
        # 编码落后时直接取当前时隙，避免追赶已从口型缓冲移除的旧帧。
        track.video_catchup_slots = 0
    sender = RTCRtpSender(track, self)
    receiver = None
    try:
        if self.kind == "audio":
            codec = RTCRtpCodecParameters(mimeType="audio/PCMA", clockRate=8000, channels=1, payloadType=8)
            receiver = RTCRtpReceiver("audio", self)
            receiver._track = RemoteStreamTrack("audio")
            receiver._set_rtcp_ssrc(sender._ssrc)
            if session.settings.pcma_plc:
                _configure_receiver(receiver, None, opus_fec=False, pcma_plc=True)
            await receiver.receive(RTCRtpReceiveParameters(codecs=[codec]))
            session.attach(receiver.track)
        else:
            self.pace_video(sender)
            codec = RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000, payloadType=self.pt,
                                         parameters={"packetization-mode": "1", "profile-level-id": "42e01f"})
        await sender.send(RTCRtpSendParameters(codecs=[codec]))
        async with asyncio.TaskGroup() as group:
            group.create_task(self.read_control(sender, receiver))
            if receiver:
                group.create_task(self.read_audio(receiver))
    finally:
        if receiver:
            await receiver.stop()
        await sender.stop()
```

`StudioTrack` 把 Session 的输出交给 RTP sender。音频分支建立 PCMA receiver 并 attach 输入轨，视频分支配置 H264；发送启动后，TaskGroup 管理控制报文和音频接收。退出时 finally 停止 receiver 与 sender，关闭 socket 的逻辑另在 `close()`。

可以留意为什么只有音频分支创建 read_audio()：视频分支没有接收轨可读，所以无需读取接收音频。而在 TaskGroup 中，一旦 read_control() 异常，组内的 read_audio() 会被一同取消，随后 finally 会停止 receiver 与 sender。

打开 [sip/media.py](../../services/studio/sip/media.py) 的 SipMedia.run(session)：
1. 为当前 session 创建 StudioTrack，并构造 aiortc 的 RTCRtpSender。
2. 音频路径创建 RTCRtpReceiver，使用 PCMA（8000 Hz）参数，之后 session.attach(receiver.track) 接到与 WebRTC 相同的输入处理。
3. 视频路径使用项目的 H264 发送配置；read_control/read_audio 在 TaskGroup 中协同收发。
4. finally 停止 receiver/sender；close() 取消运行任务、等待退出并关闭媒体 socket。

[media/connection.py](../../services/studio/media/connection.py) 的 Protocol 是共同契约：connected、rtp_snapshot、trace_fields、close。WebRTCConnection 与 SipCall 各负责接入细节，Session 只依赖共享接口和已注入的模型客户端。媒体轨由各接入端管理。

| 对比 | WebRTC | SIP |
| --- | --- | --- |
| 信令入口 | HTTP /api/rtc | PJSUA2 来电回调 |
| 描述协商 | SDP offer/answer | SIP 消息中携带 SDP |
| 网络媒体 | aiortc WebRTC 传输 | SIP 媒体适配层（RTP/RTCP，配置支持相应模式） |
| 复用 | SessionManager、Session、Conversation、StudioTrack、ModelClients | 同一组模块 |

## 四、独立练习：模拟跨接入关闭

```python
import asyncio

class FakeConnection:
    def __init__(self, transport):
        self.transport = transport
        self.connected = True

    def trace_fields(self):
        return {"transport": self.transport}

    async def rtp_snapshot(self):
        return []

    async def close(self):
        if self.connected:
            self.connected = False
            print("closed", self.transport)

async def close_session(connection):
    try:
        print("session", connection.trace_fields()["transport"])
        await asyncio.sleep(0)
    finally:
        await connection.close()

async def main():
    await asyncio.gather(
        close_session(FakeConnection("webrtc")),
        close_session(FakeConnection("sip"))
    )

asyncio.run(main())
```

输出包含两个 session 和两个 closed。共享业务函数不需要知道连接如何建立。练习加入一个挂断事件或异常，确保异步关闭真正被 await，并对照第 16 课共享关闭任务处理并发断线。此练习不会收发真实网络包。

## 五、真实媒体回归与验收

在项目 Python 3.12 环境中运行 `PYTHONPATH=services:tests/unit python -m unittest test_sip_media`。该测试使用真实的 PCMA RTP 和 SDES-SRTP 套接字，模型由替身提供，可验证 SIP 媒体进入共享长连接 ASR 队列及回复回传与关闭。若要验证完整 INVITE、ACK、BYE 信令，需要安装 PJSUA2 并按 [SIP 接入文档](../sip-plan.md) 运行 `tests/integration/smoke_sip.py`（可加 `--srtp`）。两种测试关注不同层级。

- [ ] 能说明 JS async 函数与 Python 同步事件回调的启动差异。
- [ ] 能画出典型来电信令与 RTP 媒体的分层时序。
- [ ] 能追踪 onIncomingCall、onCallState、SipMedia.run、SessionManager.close。
- [ ] 能指出 WebRTC/SIP 共用的接口与业务模块，运行替身关闭练习。

下一课：运行、日志与故障定位。
