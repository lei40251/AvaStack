# 第 18 课｜Renderer、Media 与 Avatar

> 本课分 18A、18B、18C 三次授课，从 NumPy 与 PCM 数据进入渲染及音视频时钟。

## 18A · NumPy 与 PCM

### 与 JS/TS 的关键差异

| JS/TS | Python / NumPy |
| --- | --- |
| Uint8Array、Int16Array 等以固定元素类型解释一段线性缓冲 | ndarray 有 dtype、shape、ndim、strides，可表示多维且共享数据 |
| TypedArray.map 按元素回调，返回对应类型数组 | NumPy 运算支持广播和向量化，要关注运算 dtype 与溢出 |
| subarray 共享，slice 复制 | 基本切片通常返回视图；高级索引一般复制；reshape 可能是视图或副本 |
| DataView 明确字节序读取 | np.frombuffer 能用 dtype 描述字节序和样本格式 |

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

### 与 JS/TS 的关键差异

前端经常使用 Blob、Canvas、ImageData 处理媒体，但 Studio 使用文件路径、NumPy、PyAV、OpenCV 等完成后端读取、解码和模型计算。Node path.join 返回字符串；pathlib.Path 是路径对象，可通过 / 组合、glob/iterdir 列举、read_bytes/read_text 读取。Python 的 read_bytes 是同步调用；在 async 服务中处理大量文件时仍要关注阻塞边界（第 13 课）。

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

示例在 POSIX 上均得到 assets/frame.jpg，Python 还能直接读取 suffix。目录路径不等同于图片数据；压缩 JPEG bytes 和解码后的像素 ndarray 也不同。

### 源码阅读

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

### 与 JS/TS 的关键差异

| JS/TS | Python |
| --- | --- |
| performance.now() 单位通常是毫秒 | time.perf_counter()、time.monotonic() 与 loop.time() 通常以秒为单位 |
| setTimeout/await timer 等待基于运行时调度 | asyncio.sleep 等待时间可能因事件循环繁忙而延后 |
| 浏览器媒体 API 封装许多帧时序 | Python StudioTrack 显式管理 PTS、time_base、媒体时隙与缓冲 |

```python
sample_rate = 16000
packet_ms = 20
samples = sample_rate * packet_ms // 1000
print(samples, samples * 2)
print(1 / 25, 1 / 20)
print(8 * 0.04, 4 * 0.04)
```

输出 320 640、0.04 0.05、0.32 0.16。16 kHz 单声道 s16le 的 20ms 帧是 320 样本、640 字节。25Hz 对应 40ms 一组，20fps 视频则是 50ms 一帧。PTS 是按 time_base 换算的媒体时间，不应直接当作墙钟。Trace 使用 perf_counter 计算相对时间，避免系统时间调整影响延迟测量。

### 真实播放路径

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
