# 第 18 课｜Renderer、Media 与 Avatar

> 本课分 18A、18B、18C 三次授课，从 NumPy 与 PCM 数据进入渲染及音视频时钟。

## 18A · NumPy 与 PCM

JS 用 Uint8Array、Int16Array 等以固定元素类型解释一段线性缓冲，NumPy 的 ndarray 则带 dtype、shape、ndim、strides，可以表示多维并共享数据。TypedArray.map 按元素回调、返回同类型数组，NumPy 的运算则支持广播和向量化，但要关注运算 dtype 与溢出。切片上，JS 的 subarray 共享而 slice 复制；NumPy 的基本切片通常返回视图，高级索引一般复制，reshape 可能是视图或副本。读取字节序时，DataView 需要显式指定，np.frombuffer 则能用 dtype 描述字节序和样本格式。例如：

```javascript
const samples = new Int16Array([1000, -2000, 3000, -4000])
const view = samples.subarray(1, 3)
view[0] = 8
console.log([...samples], [...samples.map(x => x * 2)])
```

```python
import numpy as np

samples = np.array([1000, -2000, 3000, -4000], dtype="<i2")
view = samples[1:3]
view[0] = 8
print(samples.tolist(), (samples * 2).tolist())
print(samples.shape, samples.ndim, samples.dtype)
matrix = samples.reshape(2, 2)
print(matrix.tolist(), np.shares_memory(matrix, samples))
```

首行均得到 [1000, 8, 3000, -4000] 和 [2000, 16, 6000, -8000]。Python 另输出形状 (4,)、维数 1、int16，矩阵为 [[1000, 8], [3000, -4000]] 且与原数组共享内存。使用 dtype="<i2" 明确 little-endian、有符号两字节整数。

### 音频归一化、广播、视图

**示例：真实 Mel 特征计算如何变换数组**（[services/studio/renderer/wav2lip_renderer.py](../../services/studio/renderer/wav2lip_renderer.py#L144-L155)）

```python
def __call__(self, pcm):
    waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    waveform = signal.lfilter(np.array([1, -0.97], np.float32), [np.float32(1)], waveform)
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(waveform, (400, 400)), 800)[::200]
    spectrum = np.abs(fft.rfft(windows * self.window)).T
    db = 20 * np.log10(np.maximum(self.basis @ spectrum, 1e-5)) - 20
    normalized = np.clip(8 * (db + 100) / 100 - 4, -4, 4)
    return np.ascontiguousarray([normalized[:, start:start + 16] for start in MEL_STARTS])[:, None]
```

第一行将小端有符号 16 位 PCM 转为 float32 并归一化。之后预加重、滑动窗口、FFT、Mel 基矩阵乘法及对数变换，得到规范化特征。最后从不同起始位置取 16 列，通过 `[:, None]` 插入一个维度供渲染使用。按 <i2 解释，一段 3200 字节 PCM 有 1600 个样本；若直接用 uint8 读取，样本数翻倍且数值按无符号字节解释，会破坏后续特征计算。

```python
import numpy as np

pcm = np.array([1000, -2000, 30000, -30000], dtype="<i2").tobytes()
waveform = np.frombuffer(pcm, dtype="<i2")
gain = np.clip(waveform.astype(np.float32) * 2, -32768, 32767).astype("<i2")
print(gain.tolist())

rgb = np.zeros((2, 3, 3), dtype=np.uint8)
rgb[:, :, :] = [10, 20, 30]
crop = rgb[:, :2, :]
crop[0, 0, 0] = 99
print(rgb[0, 0].tolist(), crop.shape, np.shares_memory(crop, rgb))
copy = crop.copy()
print(np.shares_memory(copy, rgb))
```

输出 [2000, -4000, 32767, -32768]、[99,20,30] (2,2,3) True、False。先转 float 再计算及 clip，避免 16 位整数直接乘法可能溢出。广播使最后一维的三通道值应用到各像素；裁剪是视图，改变它也影响原图。frombuffer(bytes) 形成的数组一般只读，若需要修改应复制或使用可写缓冲。

打开 [wav2lip_renderer.py](../../services/studio/renderer/wav2lip_renderer.py) 的 Mel.__call__()，它用 np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768 归一化波形。说明 PCM 字节、int16 样本和浮点特征的转换关系。

- [ ] 能解释 dtype/shape/ndim、广播、切片和复制，并预测上述输出。
- [ ] 运行增益练习，试验不 clip 的结果，说明音频溢出风险。

## 18B · 数字人渲染与素材

前端经常用 Blob、Canvas、ImageData 处理媒体，Studio 则在后端用文件路径、NumPy、PyAV、OpenCV 完成读取、解码和模型计算。Node 的 path.join 返回字符串，pathlib.Path 是路径对象，可以用 / 组合、glob/iterdir 列举、read_bytes/read_text 读取。要留意 read_bytes 是同步调用，在 async 服务里处理大量文件时仍要关注阻塞边界（第 13 课）：

```javascript
const path = require('node:path')
console.log(path.join('assets', 'frame.jpg'))
```

```python
from pathlib import Path

root = Path("assets")
path = root / "frame.jpg"
print(path.as_posix(), path.suffix)
```

示例在 POSIX 上均得到 assets/frame.jpg，Python 还能直接读取 suffix。目录路径不等同于图片数据；压缩 JPEG bytes 和解码后的像素 ndarray 也是两回事。

### 图像解码与模型输入

**示例：视频图片如何成为渲染模型的输入张量**（[services/studio/renderer/wav2lip_renderer.py](../../services/studio/renderer/wav2lip_renderer.py#L107-L122)）

```python
def frame(self, index):
    key = self.indices[index]
    full = cv2.imdecode(np.frombuffer(self.frames[key].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    face = cv2.imdecode(np.frombuffer(self.faces[key].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if full is None or face is None or face.shape != (256, 256, 3):
        raise ValueError(f"Invalid avatar frame or 256×256 crop at {key}")
    y1, y2, x1, x2 = map(int, self.boxes[index])
    if not (0 <= y1 < y2 <= full.shape[0] and 0 <= x1 < x2 <= full.shape[1]):
        raise ValueError(f"Invalid avatar crop coordinates at {key}")
    masked = face.copy()
    masked[128:] = 0
    inputs = np.concatenate((masked, face), axis=2).transpose(2, 0, 1).astype(np.float32) / 255
    return full, (y1, y2, x1, x2), inputs
```

读取压缩图像字节，OpenCV 解码为数组，验证裁剪尺寸和坐标。复制人脸图后将下半部分置零，把遮挡图与原图沿通道拼接，再由 HWC 转成 CHW、转换类型并归一化；返回整图、坐标和模型输入。对于 (256, 256, 3) 的人脸数组，沿通道拼接后是 (256, 256, 6)，transpose 后变成 (6, 256, 256)。先 `face.copy()` 是为了不改动原始人脸数据，遮挡只作用在副本上。

1. [avatar/assets.py](../../services/studio/avatar/assets.py) 负责素材生成/准备相关逻辑，先定位读取路径与输出素材的函数，了解素材并非直接等于模型输入张量。
2. [wav2lip_renderer.py](../../services/studio/renderer/wav2lip_renderer.py) 的 Avatar 类查找图像与对应人脸素材，frame() 使用 read_bytes → np.frombuffer → cv2.imdecode；JPEG 等压缩字节经解码成为图像数组。
3. Mel.__call__ 将音频 PCM 变为归一化波形、提取音频特征；Renderer.prepare/compose/render 对应素材准备、模型推理及输出帧组成。
4. Renderer.stream 在部分阻塞渲染和准备阶段使用 asyncio.to_thread，产生配对的音频和图像数据。Renderer 运行在单独服务时，Studio 通过 [direct_stream.py](../../services/studio/renderer/direct_stream.py) 的 exchange 发送音频、接收结果，解析协议载荷并调用 accept。
5. [reply_stream.py](../../services/studio/renderer/reply_stream.py) 的 RenderedReply.enqueue 对重采样后的语音分块，ReplyStream.audio 供流式 Renderer 按时隙发送。原声直驱与合成回复是两个输入来源，共享媒体输出思路。

### 动手

从可用素材中选择一个本地已有图像文件，使用 Path.read_bytes，检查文件长度，再根据项目环境使用 cv2.imdecode 或项目 Avatar.frame 阅读其 shape/dtype。对一张可写入内存的图像做切片并复制，预测修改两者的区别。避免直接覆盖真实头像素材，练习使用临时文件或数组。

- [ ] 能说明压缩图片、解码像素、音频特征、模型输出的区别。
- [ ] 能追踪 Renderer 的输入、计算、输出和 Studio 接收路径。

## 18C · 媒体播放与音视频同步

前端用 performance.now() 计时，单位通常是毫秒；Python 的 time.perf_counter()、time.monotonic() 与 loop.time() 通常以秒为单位。setTimeout 或 await timer 依赖运行时调度，asyncio.sleep 的实际等待也可能因事件循环繁忙而延后。浏览器的媒体 API 封装了许多帧时序，Python 的 StudioTrack 则显式管理 PTS、time_base、媒体时隙与缓冲。从这些常量可以看出时间关系：

```python
sample_rate = 16000
packet_ms = 20
samples = sample_rate * packet_ms // 1000
print(samples, samples * 2)
print(1 / 25, 1 / 20)
print(8 * 0.04, 4 * 0.04)
```

输出 320 640、0.04 0.05、0.32 0.16。16 kHz 单声道 s16le 的 20ms 帧是 320 样本、640 字节。25Hz 对应 40ms 一组，20fps 视频则是 50ms 一帧。PTS 是按 time_base 换算的媒体时间，不应直接当作墙钟。Trace 使用 perf_counter 计算相对时间，避免系统时间调整影响延迟测量。

### 播放队列、时隙与音视频同步

**示例：真实播放供给：队列暂时无音频时输出静音**（[services/studio/renderer/reply_stream.py](../../services/studio/renderer/reply_stream.py#L66-L85)）

```python
async def audio(self):
    clock = asyncio.get_running_loop()
    deadline = clock.time()
    silence = bytes(2 * PCM_CHUNK_BYTES)
    while True:
        await asyncio.sleep(max(0, deadline - clock.time()))
        deadline = max(deadline + PAIR_SECONDS, clock.time() + PAIR_SECONDS / 2)
        reply = self.reply
        if reply is not None and not reply.input_ended and not reply.pcm.empty():
            pcm = reply.pcm.get_nowait()
            if pcm is not None:
                yield pcm, reply, False, None
                continue
            reply.input_ended = True
            yield silence, reply, True, None
            continue
        yield silence, None, False, None
```

`clock.time()` 和 deadline 控制时隙节奏。当前回复存在且还有队列数据时，用 get_nowait 读取 PCM；遇到 None 标记输入结束。数据尚未到达时仍可输出静音，让渲染链路继续按节奏工作。它不会因为一次空队列就结束回复。若本次队列为空、下一次有 PCM，连续两次 yield 的 reply 分别是 None 和当前回复，对应的输出先是静音、再是真正的 PCM。

[renderer/protocol.py](../../services/studio/renderer/protocol.py) 定义 SAMPLE_RATE=16000、PCM_CHUNK_BYTES=640、PAIR_FPS=25、PAIR_SECONDS=0.04、STREAM_VIDEO_FPS=20。Renderer 协议的普通下行消息含大端序号、40ms PCM、图像数据。

[reply_stream.py](../../services/studio/renderer/reply_stream.py)：
- RenderedReply.enqueue 收集 40ms 对应的 PCM 块，最后用补零对齐。
- ReplyStream.audio 依据 loop.time() 的 deadline 从 PCM 队列按节奏送出数据，空闲时发送静音。
- accept() 把音画放到同一个 slot；首个回复和后续回复使用不同 lead，FIRST_REPLY_LEAD_SLOTS=8、PLAYOUT_LEAD_SLOTS=4 对应 320ms 和 160ms 的调度提前量。实际端到端延迟还包含其它等待及配置，不等于这两个常数。
- play_to_end 等待渲染结束和目标播放时刻。

[media/playback.py](../../services/studio/media/playback.py) 中 Playback 是普通/批量播放的共享状态，包含 starts、pcm、video、finished、audio_done 与 underrun_frames。 [media/tracks.py](../../services/studio/media/tracks.py) 中 StudioTrack.recv() 计算下一帧时间；缓冲不足且尚未结束时补静音而不推进 PCM 读取；视频取与时间匹配的帧；设置 frame.pts 和 frame.time_base。流式路径 recv_stream_frame() 从同一时隙读音画，并按各自发送节奏取样。

### 模拟缓冲

```python
def simulate(chunks_per_tick, initial):
    available = initial
    underruns = 0
    for arrival in chunks_per_tick:
        available += arrival
        if available:
            available -= 1
        else:
            underruns += 1
    return underruns

arrival = [1, 0, 0, 2, 0, 2]
print(simulate(arrival, 0), simulate(arrival, 2))
```

输出 2 0。初始缓冲 2 块可吸收本例的短暂生产停顿，但通常需多等 2 个块的生产时间。真实系统还受时钟、网络、帧丢失及编码影响。

- [ ] 能计算采样数、PCM 字节数、帧周期及 PTS 对应实际时间。
- [ ] 能追踪一帧音频、视频从 Renderer 到 StudioTrack.recv 的路径。
- [ ] 能说明为何缓冲可减少欠载，但也会提高首次播放延迟。

## 本课总验收

- [ ] 三次分课均通过；能连接 NumPy 数据表示、素材渲染和媒体时钟。
- [ ] 能解释 JS TypedArray 和 NumPy 的关键差异，独立完成增益/裁剪/播放时序练习。
- [ ] 能根据实际项目常量和播放方式解释缓冲与同步。

下一课：WebRTC 与 RTP 媒体传输。
