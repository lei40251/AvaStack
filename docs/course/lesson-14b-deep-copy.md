# 第 14B 课补充｜JavaScript 和 Python 能深拷贝 WebRTC 连接吗？

**创建第二路独立通话时，可以复用配置，但要新建连接并完成协商。** 如果只是想让两个消费者使用同一个麦克风，可以用 `MediaStreamTrack.clone()` 创建另一条轨道。这两个需求涉及不同的资源，所以做法也不同。

## 1. 复制普通数据

下面的 JavaScript 示例可以在现代浏览器控制台中分别运行。

```javascript
{
    const a = { name: "Studio", voices: ["A", "B"] };
    const b = structuredClone(a);

    b.voices.push("C");

    console.log(a.voices);              // ["A", "B"]
    console.log(b.voices);              // ["A", "B", "C"]
    console.log(a.voices === b.voices); // false
}
```

这里的 `structuredClone()` 复制了外层对象和内层数组。换成 `const b = { ...a }`，两个对象就会共享同一个 `voices` 数组。

Python 中可以用 `copy.deepcopy()` 达到相同效果。两种语言支持复制的对象范围有所不同。

```python
import copy

a = {"name": "Studio", "voices": ["A", "B"]}
b = copy.deepcopy(a)
b["voices"].append("C")

print(a["voices"])                 # ['A', 'B']
print(b["voices"])                 # ['A', 'B', 'C']
print(a["voices"] is b["voices"])  # False
```

## 2. 为什么复制不了 RTCPeerConnection？

```javascript
{
    const pc1 = new RTCPeerConnection();
    try {
        const pc2 = structuredClone(pc1);
        console.log(pc2);
    } catch (error) {
        console.log(error.name); // DataCloneError
    } finally {
        pc1.close();
    }
}
```

浏览器没有为 `RTCPeerConnection` 提供结构化克隆支持。即使还没发起通话，上面的复制也会失败。

理解原因时，可以把一次已建立的连接分成两层来看。

```text
JavaScript 中的 RTCPeerConnection 对象
    └── 浏览器维护的连接状态和资源
        ├── ICE 候选地址与选中的网络路径
        ├── DTLS 握手状态与 SRTP 媒体传输状态
        ├── RTP 发送器和接收器
        └── 底层网络套接字
```

即使能把当前状态逐项抄下来，对端也没有因此建立第二路连接。要发起独立通话，需要新建 PeerConnection，添加所需的媒体轨道，并通过应用的信令流程与对端交换 SDP 和 ICE 信息。

### 展开运算符和 JSON 能绕过去吗？

```javascript
{
    const pc1 = new RTCPeerConnection();
    try {
        const spread = { ...pc1 };
        const json = JSON.parse(JSON.stringify(pc1));

        console.log(spread instanceof RTCPeerConnection); // false
        console.log(typeof spread.createOffer);           // "undefined"
        console.log(typeof json.createOffer);             // "undefined"
    } finally {
        pc1.close();
    }
}
```

展开运算符只复制对象自身可枚举的属性。JSON 往返只能保留可序列化的数据。两者都无法重建原型上的方法和浏览器内部维护的连接。

## 3. Promise 和 asyncio.Task 也有运行状态

```javascript
{
    const original = new Promise(resolve => {
        setTimeout(() => resolve("原任务完成"), 1000);
    });

    try {
        structuredClone(original);
    } catch (error) {
        console.log(error.name); // DataCloneError
    }

    original.then(console.log); // 约 1 秒后输出“原任务完成”
}
```

如果两个调用方只需要同一个结果，可以分别等待同一个 Promise。如果要执行两次操作，就调用两次启动操作的函数。复制 Promise 无法启动第二个定时器或第二次网络请求。

Python 的 `asyncio.Task` 还关联着协程的执行位置、事件循环和正在等待的对象。下面的例子展示了共享一次执行与启动两次执行的区别。

```python
import asyncio


async def worker(name):
    print("启动", name)
    await asyncio.sleep(0.1)
    return name


async def main():
    shared = asyncio.create_task(worker("A"))
    print(await asyncio.gather(shared, shared))  # 只启动一次 A，结果为 ['A', 'A']

    first = asyncio.create_task(worker("B"))
    second = asyncio.create_task(worker("C"))
    print(await asyncio.gather(first, second))   # 分别启动 B 和 C，结果为 ['B', 'C']


asyncio.run(main())
```

## 4. 为什么 MediaStreamTrack 可以 clone？

浏览器专门定义了轨道的复制规则。调用 `track.clone()` 会创建一条拥有独立 ID 的新轨道，两条轨道仍然共享底层媒体源。

```text
同一个麦克风音频源
    ├── track1 → 消费者 A
    └── track2 → 消费者 B
```

下面的示例需要在 HTTPS 或 localhost 页面运行，并允许浏览器访问麦克风。示例结束时会停止两条轨道。

```javascript
(async () => {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const [track1] = stream.getAudioTracks();
    let track2;

    try {
        track2 = track1.clone();
        console.log(track1 === track2);       // false
        console.log(track1.id === track2.id); // false

        track1.stop();
        console.log(track1.readyState); // "ended"
        console.log(track2.readyState); // 音频源正常时为 "live"
    } finally {
        track2?.stop();
        stream.getTracks().forEach(track => track.stop());
    }
})().catch(console.error);
```

这也解释了一个常见现象。挂断时只停止原始流里的轨道，克隆出来的轨道可能仍在使用麦克风。排查麦克风占用时，要检查应用创建的所有轨道，包括没有加入原始流的克隆轨道。

## 5. 回到 Studio 的会话创建流程

在 [SessionManager.create()](../../services/studio/session/session_manager.py#L29-L41) 中，管理器先检查容量，再调用 `connect()` 获取连接并构造 Session。[WebRTC 接入入口](../../services/studio/api/webrtc.py#L106-L119) 传入的工厂是 `lambda: WebRTCConnection(ice)`。

| 需要处理的内容 | 新会话中的做法 |
|---|---|
| 配置和普通数据 | 只读配置可以复用，需要独立修改的嵌套数据按需复制 |
| 会话 ID | 生成新 ID |
| 模型客户端 | 按项目设计共享，避免为每个会话复制连接池 |
| WebRTC 连接 | 新建 PeerConnection，独立协商 |
| 音频队列 | 新建空队列，避免带入上一会话的音频 |
| 后台任务 | 为新会话启动独立任务 |
| 对话历史 | 根据业务需求决定是否保留 |

判断是否应该深拷贝时，先问自己需要的是**一份独立的数据、同一资源的另一个使用者，还是一次全新的操作**。这三种需求分别对应数据复制、按接口规则共享资源，以及重新创建或启动。
