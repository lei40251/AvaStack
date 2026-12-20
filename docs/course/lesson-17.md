# 第 17 课｜Providers 与流式模型调用

> 目标：掌握 Python 二进制数据、HTTP/WebSocket 流、文本与音频格式、网络异常，以及 Studio 的模型客户端。

前端的 string 按 UTF-16 代码单元计 length，Python 的 str 按 Unicode 码位计 len，只有编码后的 bytes 长度才是字节数。JS 用 ArrayBuffer / Uint8Array 表示缓冲，Python 则区分不可变的 bytes、可变的 bytearray 和提供底层缓冲视图的 memoryview。切片语义也不完全一样：Uint8Array.slice() 复制而 subarray() 共享，bytes/bytearray 的普通切片通常得到独立值，memoryview 的切片则共享底层缓冲。编码转换上，TextEncoder / TextDecoder 对应 str.encode("utf-8") 与 bytes.decode("utf-8")。看一个例子：

```javascript
const buf = new Uint8Array([1, 2, 3])
const copy = buf.slice(1)
const view = buf.subarray(1)
view[0] = 9
console.log([...buf], [...copy])
console.log(new TextEncoder().encode('你好').length)
```

```python
buf = bytearray([1, 2, 3])
copied = buf[1:]
with memoryview(buf) as view:
    tail = view[1:]
    tail[0] = 9
    tail.release()
print(list(buf), list(copied))
print(len("你好"), len("你好".encode("utf-8")))
```

JS 输出 [1,9,3] [2,3]、6；Python 输出 [1,9,3] [2,3]、2 6。memoryview 对可变缓冲的修改可反映到原对象。bytearray 有活动 view 时通常不能改变长度，需要明确视图释放和缓冲所有权；bytes 则不能直接修改元素。

持续收到二进制块时，bytearray.extend 可减少反复创建整段 bytes 的开销；需要稳定不可变载荷时使用 bytes(buffer)。网络分块大小不能保证恰好匹配文本字符、PCM 样本或应用协议帧：

```python
import codecs

decoder = codecs.getincrementaldecoder("utf-8")()
data = "你好".encode()
first = decoder.decode(data[:2])
second = decoder.decode(data[2:], final=True)
print(repr(first), second)

pcm = b"\x01\x00\xff\xff"
print(len(pcm), int.from_bytes(pcm[:2], "little", signed=True),
      int.from_bytes(pcm[2:4], "little", signed=True))
```

输出 '' 你好、4 1 -1。UTF-8 字符跨网络块时，可使用增量解码器或按协议边界累积。单声道 s16le PCM 每个样本两字节，小端序、有符号 16 位。bytes 长度是字节数，不能直接当样本数。

## 一、HTTP 和 WebSocket 的调用方式

HTTP 请求适合请求/响应及流式正文，响应状态错误需要显式检查。WebSocket 是双向持续连接，可分别收发 JSON 和二进制消息。Python aiohttp 通常通过 async with 管理响应或连接，通过 async for 或 await receive 接收数据；JS 的 fetch/reader/WebSocket 事件处理要遵循对应 API 的释放、超时及取消约定。JS 习惯用 Promise 配合 stream reader 读取数据，Python 这里用 async for 读取流；同步回调直接调用，异步回调需要 await，两类回调不要混用。

源码地图：[providers](../../services/studio/providers/)。

| 客户端 | 输入与输出 | 阅读重点 |
| --- | --- | --- |
| ASRClient | 会话 PCM 音频队列 → FunASR 分段事件 | 持续 WebSocket、发送任务、分段回调与连接关闭 |
| LLMClient | 文本和会话提示 → SSE 增量文本 | _reply_chunks、queue_reply_sentences 与 [DONE] |
| TTSClient | 分句文本、spk_id → s16le PCM 块 | 合成请求、缓存、字节限制、回调 |
| RendererClient | PCM/音频及渲染设置 → 视频数据 | HTTP 渲染响应、失败检查；流式原声直驱还由 renderer 模块处理 |

ModelClients 接收共享 HTTP 客户端和每引擎设置，提供上述四类依赖。

## 二、HTTP 流式合成与媒体格式

[tts_client.py](../../services/studio/providers/tts_client.py) 的 synthesize(text, trace, ...) 对缓存命中直接返回 PCM 并调用回调；未命中向 /inference_sft POST 数据，在 async with 内调用 response.raise_for_status()。

**示例：TTS 接收时同时累积 PCM 并向下游传送**（[services/studio/providers/tts_client.py](../../services/studio/providers/tts_client.py#L53-L85)）

```python
async with self.http.post(
    self.settings.tts_url + "/inference_sft",
    data={"tts_text": text, "spk_id": self.settings.tts_speaker},
) as response:
    response.raise_for_status()
    audio = bytearray()
    max_audio_bytes = self.settings.tts_sample_rate * 2 * self.settings.tts_max_audio_seconds
    async for part in response.content.iter_chunked(4096):
        if mark_first_bytes and not audio:
            trace.mark("tts.first_bytes")
        audio.extend(part)
        if len(audio) > max_audio_bytes:
            raise ProviderError("tts_audio_too_long")
        if on_chunk is not None:
            on_chunk(part)
        if on_chunk_async is not None:
            await on_chunk_async(part)
    if not audio or len(audio) % 2:
        raise ProviderError("tts_invalid_pcm")
    pcm = bytes(audio)
    if self.settings.tts_cache_size:
        self.tts_cache[text] = pcm
        self.tts_cache.move_to_end(text)
        while len(self.tts_cache) > self.settings.tts_cache_size:
            self.tts_cache.popitem(last=False)
    return pcm
```

POST 的表单包含文本及音色；`iter_chunked(4096)` 按网络数据分块返回字节，`audio.extend()` 累计完整回复，并限制最大音频大小。回调立即收到分片，异步回调还可以在下游队列满时等待。结束后检查 PCM 有内容且为 16 位样本字节的整数倍，再转成不可变 bytes 并维护缓存。

这里可以算一下：`tts_sample_rate=22050`、`tts_max_audio_seconds=15` 时最大允许 22050 × 2 × 15 = 661500 字节；4096 只是每块上限，并不意味着 PCM 帧边界固定。真实代码还设置首次字节 trace、总长度上限，并处理同步 on_chunk。max_audio_bytes = tts_sample_rate × 2 × tts_max_audio_seconds，最终检查音频非空且字节数为偶数，再冻结为 bytes。OrderedDict 缓存用移动到末尾与 popitem(last=False) 实现按容量淘汰。不同引擎/音色由各自 ModelClients 独立缓存。

ASR 用 bytearray 按批累积待发送音频（[asr_client.py](../../services/studio/providers/asr_client.py#L32-L44)）

```python
async def send_asr_pcm(ws, audio):
    pending = bytearray()
    while (part := await audio.get()) is not None:
        pending.extend(part)
        if len(pending) >= 1920:
            await ws.send_bytes(pending)
            pending.clear()
    if pending:
        await ws.send_bytes(pending)
```

这里 audio 是 AudioInput.asr_audio_queue，send_bytes 发送 WebSocket 二进制消息。16 kHz 单声道 s16le 每毫秒占 32 字节，1920 字节对应 60 ms。达到阈值即发送并清空；None 仅在会话输入结束时投递，残留仍会发完。

进一步打开 [asr_client.py](../../services/studio/providers/asr_client.py#L54-L93)：stream_recognize() 在会话建立后发送 asr_start(session_id)，由 TaskGroup 同时组织发送和接收。普通识别结果经 on_segment(event) 回调交给 Session；该回调直接执行，和 JS 的 WebSocket onmessage 类似，只有需要调用异步操作时才显式创建 Task。

一次正常对话中的 WebSocket 消息关系：

| 消息方向 | 信号或字段 | 生命周期 |
| --- | --- | --- |
| Studio → FunASR（JSON） | mode=2pass、wav_name=Session ID、audio_fs=16000 | 每个 ASR 连接开始一次 |
| Studio → FunASR（二进制） | 持续的 PCM | 整个会话 |
| FunASR → Studio（JSON） | index、slice_type=0/1、text | 分段的在线预览 |
| FunASR → Studio（JSON） | index、slice_type=2、text | 一轮最终结果，通过 Turn 的 Future 提交 |
| Studio → FunASR（JSON） | is_speaking=false、is_end=true | 会话音频输入关闭 |
| FunASR → Studio（JSON） | is_final=true | 在 stopping 置位后完成连接关闭 |

注意生成轮次终稿时的 slice_type=2 与识别连接终止时的 is_final=true 分别控制两种生命周期。Session.on_asr_segment() 根据 index 组织轮次；stream_recognize() 在发送结束标记后等待 is_final=true，截止时间为 3 秒。WebSocket 提前关闭或服务端 error 会触发异常退出并清理发送任务，详见第 10、16 课。

Renderer 将 PCM 转为 WAV，再流式接收 MP4（[renderer_client.py](../../services/studio/providers/renderer_client.py#L43-L71)）

```python
async def render(self, pcm, trace):
    if not self.settings.render_url:
        trace.mark("render.demo_video")
        asset = Path(__file__).parents[1] / "assets" / "demo.mp4"
        return await asyncio.to_thread(decode_video, asset, loop=True)

    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, self.settings.tts_sample_rate, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    async with self.http.post(
        self.settings.render_url + "/render",
        data=stream.getvalue(),
        headers={"Content-Type": "audio/wav"},
    ) as response:
        response.raise_for_status()
        data = bytearray()
        async for part in response.content.iter_chunked(64 * 1024):
            if not data:
                trace.mark("render.first_bytes")
            data.extend(part)
            if len(data) > 32 * 1024 * 1024:
                raise ProviderError("render_video_too_large")
    return await asyncio.to_thread(decode_video, data, native_size=self.settings.demo_mode_picker)
```

PCM 本身没有 WAV 文件头；wave.open 写入格式头，HTTP 请求携带 audio/wav。响应按块累积并限制 32 MiB，退出响应上下文后在线程中解码视频。

打开 [renderer_client.py](../../services/studio/providers/renderer_client.py) 的 render()：没有 render_url 时加载内置 demo.mp4；否则使用 io.BytesIO、wave.open 将 PCM 封装为 WAV（包含采样率和声道等头部），POST /render，限制响应体大小，再将 decode_video 放到线程执行。裸 PCM、WAV 文件和返回的压缩 MP4 是不同格式。decode_video() 用 PyAV 读取帧和 fps，形成 RenderedVideo。

上游 HTTP/WS 错误、无效正文、超时或模型错误都可能向 Conversation 传播。ProviderError 带业务原因（如 llm_empty_response、tts_invalid_pcm）；查看 [errors.py](../../services/studio/providers/errors.py) 与 conversation.py 中如何记录失败。流式生产时异常需要 TaskGroup 等机制取消其他任务，不能直接吞掉异常后继续等待空队列。

## 三、模型流与缓存的真实测试

项目测试中的 FunASR WebSocket、LLM SSE、TTS HTTP 替身（[test_model_clients.py](../../tests/unit/test_model_clients.py#L18-L45)）

```python
async def test_sentence_stream_and_voice_cache(self):
    requests = []

    async def recognize(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.assertEqual((await ws.receive_json())["audio_fs"], 16000)
        self.assertEqual(len(await ws.receive_bytes()), 1920)
        await ws.send_json({"index": 0, "slice_type": 2, "text": "你好", "is_final": False})
        self.assertTrue((await ws.receive_json())["is_end"])
        await ws.send_json({"is_final": True})
        return ws

    async def reply(request):
        body = await request.json()
        self.assertEqual(body["messages"][-1]["content"], "你好")
        event = {"choices": [{"delta": {"content": "第一句。第二句！"}}]}
        return web.Response(text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n")

    async def synthesize(request):
        form = await request.post()
        requests.append((form["spk_id"], form["tts_text"]))
        return web.Response(body=bytes(640))

    app = web.Application()
    app.router.add_get("/asr", recognize)
    app.router.add_post("/chat/completions", reply)
    app.router.add_post("/inference_sft", synthesize)
```

测试服务的 recognize handler 读取真实客户端发送的采样率和 PCM，先返回一轮最终分段，再等待会话结束标记；reply 校验输入文本后返回 SSE 响应；synthesize 按实际表单字段记录音色与文本并返回 640 字节的音频。三个处理函数注册到临时 aiohttp 服务。

真实客户端在该测试中执行完整分句合成（[test_model_clients.py](../../tests/unit/test_model_clients.py#L59-L78)）

```python
clients = ModelClients(http, settings)
trace = Trace("test", "turn")
audio = asyncio.Queue()
for part in (bytes(640), bytes(1280)):
    audio.put_nowait(part)
received = asyncio.Queue()
async with asyncio.TaskGroup() as tasks:
    tasks.create_task(clients.asr.stream_recognize(audio, "session", received.put_nowait))
    text = (await received.get())["text"]
    audio.put_nowait(None)
sentences = asyncio.Queue(maxsize=2)
chunks = []
async with asyncio.TaskGroup() as tasks:
    tasks.create_task(clients.llm.queue_reply_sentences(text, trace, sentences))
    tasks.create_task(clients.tts.synthesize_sentences(sentences, trace, chunks.append))
self.assertEqual(chunks, [bytes(640), bytes(640)])
await clients.tts.synthesize("第一句。", trace)
other = ModelClients(http, replace(settings, tts_speaker="B"))
await other.tts.synthesize("第一句。", trace)
self.assertEqual(requests, [("A", "第一句。"), ("A", "第二句！"), ("B", "第一句。")])
```

创建实际 ModelClients，向音频队列写入两片 PCM，接收 ASR 分段“你好”后关闭识别输入，LLM 生产句子、TTS 消费，断言两块音频；随后再次合成同一句并换音色，确认同音色命中缓存而不同音色独立请求。

按第 14 课的环境说明运行：

```bash
PYTHONPATH=services:tests/unit python -m unittest test_model_clients
```

练习：在学习副本调整假 SSE 服务返回的 error 字段或让 TTS 返回奇数字节，看看会触发第 11、17 课中的哪一条错误处理路径，再用测试验证。

## 四、验收

- [ ] 能区分 str、bytes、bytearray、memoryview 和 JS 对应缓冲，解释视图、拷贝及文本编码。
- [ ] 能说明 ASR、LLM、TTS、Renderer 各自的输入输出，以及分片为何不等同完整消息。
- [ ] 能区分 slice_type=2 的轮次终稿和 is_final=true 的会话关闭信号，解释何时发送 EOF。
- [ ] 能预测二进制对比例题并完成真实 Provider 的替身服务测试和错误路径验证。
- [ ] 能定位 HTTP 响应错误、解析错误和 PCM 错误的源码入口。

下一课：NumPy、数字人渲染与音视频同步。
