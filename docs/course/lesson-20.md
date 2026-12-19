# 第 20 课｜SIP 电话接入

> 目标：理解 SIP 信令和 RTP 音视频复用 Studio 会话的方式，比较 WebRTC/SIP 接入及资源清理。无需 PJSUA2 或真实电话即可完成主要 Python 练习。

## 一、与 JS/TS 的关键差异

前端常在事件回调中调用 async 函数，JS 会立即执行至首次 await；Python 的同步回调若只调用 async def，得到协程却没有执行。若回调在当前事件循环线程中发生，可用 create_task 调度；来自其他线程的回调则需通过 loop.call_soon_threadsafe 或 run_coroutine_threadsafe 将工作交给正确的循环，不能直接假定有 running loop。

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

JS 输出 async work、event returned；Python 默认调度下输出 event returned、async work。如果 Python 同步回调直接写 connect() 且不等待或调度，协程不会运行。这和 SIP 库的同步事件函数如何开启/回收媒体任务直接相关。

## 二、电话信令与媒体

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

## 三、阅读来电、确认与回收

打开 [sip/signaling.py](../../services/studio/sip/signaling.py)。

- SipEndpoint.start() 设置 pjsua2 的配置、UDP 传输、账号和回调；当前实现设置 threadCnt=0、mainThreadOnly=True，poll() 在 asyncio 循环内周期调用 libHandleEvents(0)。因此同步回调能够在运行循环中 create_task。
- Trunk.onIncomingCall() 创建 SipCall，按项目设置校验对端、accepting 状态、解析 SDP、选择音频和可选视频。创建会话时通过 owner.sessions.create(lambda: call, owner.providers, settings, auto=True, ...) 注入 SipCall 作为连接；选择或资源失败时返回相应 SIP 状态。
- SipCall.onCallSdpCreated() 处理媒体 SDP answer；onCallState() 在 confirmed 时调度 SipMedia.run(session)，断开时安排关闭 session。
- 媒体任务失败时 media_done() 可以触发会话回收。SipCall.close() 等待各媒体关闭，再清空引用，必要时 hangup。应用关闭时 SipEndpoint.stop() 停止轮询、释放账号与 PJLIB 资源。

SIP 来电容量使用同一个 SessionManager，与 WebRTC 并不是独立的业务系统。可选依赖只在配置启用 SIP 时导入；学习时先通过阅读源码和替身了解接口，不需要安装或启用 SIP 服务。

## 四、SipMedia 的音频与视频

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

## 五、独立练习：模拟跨接入关闭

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

## 六、验收

- [ ] 能说明 JS async 函数与 Python 同步事件回调的启动差异。
- [ ] 能画出典型来电信令与 RTP 媒体的分层时序。
- [ ] 能追踪 onIncomingCall、onCallState、SipMedia.run、SessionManager.close。
- [ ] 能指出 WebRTC/SIP 共用的接口与业务模块，运行替身关闭练习。

下一课：运行、日志与故障定位。
