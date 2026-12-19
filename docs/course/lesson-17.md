# 第 17 课｜Providers 与流式模型调用

> 目标：掌握 Python 二进制数据、HTTP/WebSocket 流、文本与音频格式、网络异常，以及 Studio 的模型客户端。

## 一、与 JS/TS 的关键差异

| JS/TS | Python |
| --- | --- |
| string 按 UTF-16 代码单元计 length | str 按 Unicode 码位计 len；编码后 bytes 长度才是字节数 |
| ArrayBuffer / Uint8Array | bytes 不可变，bytearray 可变，memoryview 提供底层缓冲的视图 |
| Uint8Array.slice() 复制，subarray() 共享 | bytes/bytearray 普通切片通常得到独立值；memoryview 切片共享底层缓冲 |
| TextEncoder / TextDecoder | str.encode("utf-8") 与 bytes.decode("utf-8") |
| Promise 与 stream reader | async for 读取流；同步回调直接调用，异步回调需要 await |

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

JS 输出 [1,9,3] [2,3]、6；Python 输出 [1,9,3] [2,3]、2 6。memoryview 对可变缓冲的修改可反映到原对象。bytearray 有活动 view 时通常不能改变长度；需要明确视图释放和缓冲所有权。bytes 不能直接修改元素。

### 拼接与分片

持续收到二进制块时，bytearray.extend 可减少反复创建整段 bytes 的开销；需要稳定不可变载荷时使用 bytes(buffer)。网络分块大小不能保证恰好匹配文本字符、PCM 样本或应用协议帧。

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

## 二、HTTP 和 WebSocket 的调用方式

HTTP 请求适合请求/响应及流式正文，响应状态错误需要显式检查。WebSocket 是双向持续连接，可分别收发 JSON 和二进制消息。Python aiohttp 通常通过 async with 管理响应或连接，通过 async for 或 await receive 接收数据；JS 的 fetch/reader/WebSocket 事件处理要遵循对应 API 的释放、超时及取消约定。

源码地图：[providers](../../services/studio/providers/)。

| 客户端 | 输入与输出 | 阅读重点 |
| --- | --- | --- |
| ASRClient | PCM 音频 → 识别文本/分段事件 | WS 中的配置、音频、结束消息及结果解析 |
| LLMClient | 文本和会话提示 → SSE 增量文本 | _reply_chunks、queue_reply_sentences 与 [DONE] |
| TTSClient | 分句文本、spk_id → s16le PCM 块 | 合成请求、缓存、字节限制、回调 |
| RendererClient | PCM/音频及渲染设置 → 视频数据 | HTTP 渲染响应、失败检查；流式原声直驱还由 renderer 模块处理 |

ModelClients 接收共享 HTTP 客户端和每引擎设置，提供上述四类依赖。

## 三、读 TTS 合成实现

[tts_client.py](../../services/studio/providers/tts_client.py) 的 synthesize(text, trace, ...) 对缓存命中直接返回 PCM 并调用回调；未命中向 /inference_sft POST 数据，在 async with 内调用 response.raise_for_status()。

```python
audio = bytearray()
async for part in response.content.iter_chunked(4096):
    audio.extend(part)
    if on_chunk_async is not None:
        await on_chunk_async(part)
```

真实代码还设置首次字节 trace、总长度上限，并处理同步 on_chunk。4096 是每块上限，不是固定数据帧大小。max_audio_bytes = tts_sample_rate × 2 × tts_max_audio_seconds，最终检查音频非空且字节数为偶数，再冻结为 bytes。OrderedDict 缓存用移动到末尾与 popitem(last=False) 实现按容量淘汰。不同引擎/音色由各自 ModelClients 独立缓存。

进一步打开 [asr_client.py](../../services/studio/providers/asr_client.py) 的 recognize()：它发 asr_start 配置，建立 sender 任务发送 PCM 和 ASR_END；接收侧解析 message.data 中的 JSON，把 2pass-online 作为在线预览、以 2pass-offline 段更新最终结果。输入结束后设置等待终稿的 deadline，使用 finalized 判断是否得到有效结束信号。对照 recognize 的 finally，理解发送任务如何回收。持续会话 ASR 则通过 stream_recognize 与 Session 的分段回调协同，见第 16 课。

打开 [renderer_client.py](../../services/studio/providers/renderer_client.py) 的 render()：没有 render_url 时加载内置 demo.mp4；否则使用 io.BytesIO、wave.open 将 PCM 封装为 WAV（包含采样率和声道等头部），POST /render，限制响应体大小，再将 decode_video 放到线程执行。裸 PCM、WAV 文件和返回的压缩 MP4 是不同格式。decode_video() 用 PyAV 读取帧和 fps，形成 RenderedVideo。

上游 HTTP/WS 错误、无效正文、超时或模型错误都可能向 Conversation 传播。ProviderError 带业务原因（如 llm_empty_response、tts_invalid_pcm）；查看 [errors.py](../../services/studio/providers/errors.py) 与 conversation.py 中如何记录失败。流式生产时异常需要 TaskGroup 等机制取消其他任务，不能直接吞掉异常后继续等待空队列。

## 四、独立练习：模拟流式模型响应

```python
import asyncio
import json

async def fake_response():
    events = [
        {"choices": [{"delta": {"content": "你好"}}]},
        {"choices": [{"delta": {"content": "。"}}]},
    ]
    for event in events:
        await asyncio.sleep(0)
        yield ("data: " + json.dumps(event) + "\n").encode()
    yield b"data: [DONE]\n"

async def read_reply(response):
    async for raw in response:
        line = raw.decode().strip()
        if line == "data: [DONE]":
            break
        if line.startswith("data:"):
            event = json.loads(line[5:])
            if event.get("error"):
                raise ValueError("upstream failed")
            choices = event.get("choices", [])
            if choices:
                text = choices[0].get("delta", {}).get("content")
                if text:
                    yield text

async def main():
    reply = "".join([chunk async for chunk in read_reply(fake_response())])
    print(reply)

asyncio.run(main())
```

输出 `你好。`。示例输入恰好按 SSE 行分割；真实实现依赖 aiohttp content 的逐行读取。增加一个 error 事件，确认解析器抛异常；另写 fake TTS 异步迭代器，连续产出 bytes，模拟累积长度检查和 odd-length PCM 检查。

项目测试 [test_model_clients.py](../../tests/unit/test_model_clients.py) 已有本地假 ASR、LLM、TTS 服务。阅读 test_sentence_stream_and_voice_cache() 中请求的实际字段和缓存隔离断言，在兼容环境运行（见第 14 课）。

## 五、验收

- [ ] 能区分 str、bytes、bytearray、memoryview 和 JS 对应缓冲，解释视图、拷贝及文本编码。
- [ ] 能说明 ASR、LLM、TTS、Renderer 各自的输入输出，以及分片为何不等同完整消息。
- [ ] 能预测二进制对比例题并完成 fake 流解析和错误路径。
- [ ] 能定位 HTTP 响应错误、解析错误和 PCM 错误的源码入口。

下一课：NumPy、数字人渲染与音视频同步。
