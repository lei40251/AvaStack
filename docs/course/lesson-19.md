# 第 19 课｜WebRTC 与 RTP 媒体传输

> 目标：从第 15 课的信令进一步理解媒体传输、包格式、连接与丢包诊断，掌握 struct 和网络字节序。

## 一、WebRTC 分层认知

```text
HTTP offer/answer（信令，自定义 API）
        ↓ SDP 描述媒体、编码与传输参数
ICE（候选和连通性检查；STUN/TURN 等参与）
        ↓ 可用网络路径
DTLS 握手 / SRTP 密钥协商 → SRTP/SRTCP 保护媒体及控制消息
        ↓
RTP 音视频媒体 / RTCP 质量、统计、反馈
        ↓
编解码、缓冲、MediaStreamTrack、Studio 会话
```

SDP 描述参数而不是音视频传输协议；ICE 解决路径建立问题；RTP 携带媒体和时钟信息，RTCP 提供统计、控制与反馈。DTLS-SRTP 路径为媒体建立密钥。RTP 时间戳与媒体采样时钟有关，不能直接解释为毫秒；不同媒体可能有不同 clock rate。

如果你熟悉浏览器里的 RTCPeerConnection 和 getStats()，可以把 aiortc 的 RTCPeerConnection 看作它们在服务端的对应物；不同的是，Studio 在这个接口之上还加入了定制的媒体策略与诊断记录。[rtc/connection.py](../../services/studio/rtc/connection.py) 封装 aiortc RTCPeerConnection，提供 connected、trace_fields、rtp_snapshot 和 close，以满足 MediaConnection。第 15 课的 WebRTCAPI 创建它，然后设置远端描述、注册音频输入、输出轨和媒体策略。

## 二、构造和解析 RTP 固定头

标准 RTP 固定头至少 12 字节：版本、padding、extension、CSRC 数量、marker、payload type、序列号、时间戳、SSRC。项目在修复 RTP 包时，需要直接读取固定头中的序列号。

读取这些字段时，前端常用的 DataView.getUint16(offset, littleEndian) 在 Python 里对应 struct.unpack_from(format, buffer, offset)：后者返回元组，需要按下标取值，格式前缀 ! 表示网络大端序。前端的 Buffer/TypedArray/DataView 会区分视图和复制，而 Python 的 bytes、bytearray、memoryview 配合 struct 可以直接从 buffer 读取字段，不必先复制一份。看一组等价的字节序演示：

```javascript
const buf = new ArrayBuffer(4)
const view = new DataView(buf)
view.setUint16(0, 258, false)
console.log(view.getUint16(0, false), view.getUint16(0, true))
console.log((65535 + 1) & 0xffff)
```

```python
import struct

data = struct.pack("!H", 258)
print(struct.unpack("!H", data)[0], struct.unpack("<H", data)[0])
print((65535 + 1) & 0xffff)
```

两者都输出 258 513、0。网络字节序为大端；第 17 课 PCM 常为小端，两种载荷不能用同一默认字节序。使用 struct 时注意长度、格式、偏移及无符号范围。

FEC 封包对序列号定位及相对偏移的处理（[rtp_repair.py](../../services/studio/rtc/rtp_repair.py#L78-L84)）

```python
def fec_pack(packets, flex=False):
    first = struct.unpack_from("!H", packets[0], 2)[0]
    offsets = [(struct.unpack_from("!H", p, 2)[0] - first) & 65535 for p in packets]
    h, body = parity(packets)
    if max(offsets) >= 48:
        raise ValueError("FEC window too large")
```

网络字节序 !H 表示大端 16 位无符号整数，从 RTP 的第 2 字节偏移读取序列号。将其他包相对首包的差值按 16 位取模；后续按保护窗口处理偏移。

下面的固定头实验用于验证完整 12 字节字段布局，只接受无 padding、无 extension、无 CSRC 的简化头，但允许后随载荷。完整实现还应正确处理可选字段、扩展长度和边界。

```python
import struct

def pack_header(payload_type, sequence, timestamp, ssrc, *, marker=False):
    if not 0 <= payload_type <= 127:
        raise ValueError("invalid payload type")
    return struct.pack("!BBHII", 0x80, (0x80 if marker else 0) | payload_type,
                       sequence, timestamp, ssrc)

def parse_header(data):
    if len(data) < 12:
        raise ValueError("short RTP header")
    first, second, seq, ts, ssrc = struct.unpack_from("!BBHII", data)
    version = first >> 6
    if version != 2 or first & 0x3f:
        raise ValueError("unsupported header flags")
    return {"marker": bool(second & 0x80), "pt": second & 0x7f,
            "sequence": seq, "timestamp": ts, "ssrc": ssrc}

header = pack_header(111, 65535, 960, 42, marker=True)
print(len(header), parse_header(header + b"audio"))
try:
    parse_header(header[:8])
except ValueError as error:
    print(error)
```

预期 12、字段 marker=True、pt=111、sequence=65535、timestamp=960、ssrc=42；非法短头输出 short RTP header。示例检查 payload type 的 7 位范围，struct.pack 也会拒绝超出 H/I 格式范围的参数；生产代码还需处理完整的协议边界。序列号 65535 后回绕到 0，timestamp 为 32 位时钟计数，也会回绕。不同媒体时钟不同，例如 48kHz 时每 20ms 增加 960，8kHz 时每 20ms 增加 160。

真实 [rtp_repair.py](../../services/studio/rtc/rtp_repair.py) 用 struct.unpack_from("!H", packet, 2) 取序列号，并用 & 65535 做回绕偏移计算。对照简化例题查找真实字段读取、长度校验和修复逻辑。

**示例：RTP 序号回绕与冗余包的实际推断**（[services/studio/rtc/rtp_repair.py](../../services/studio/rtc/rtp_repair.py#L239-L260)）

```python
def red_sequence(sequence, timestamp, delta, duration, last_sequence, last_timestamp, padding):
    if duration <= 0 or delta % duration or delta // duration > 48:
        return None
    media_span = (timestamp - last_timestamp) & 0xFFFFFFFF
    wire_span = (sequence - last_sequence) & 65535
    if wire_span >= 32768 or media_span % duration:
        return None
    pads = sum(0 < ((seq - last_sequence) & 65535) < wire_span for seq in padding)
    if wire_span != media_span // duration + pads:
        return None
    for _ in range(delta // duration):
        sequence = (sequence - 1) & 65535
        steps = 0
        while sequence in padding:
            sequence = (sequence - 1) & 65535
            steps += 1
            if steps > 512:
                return None
    return sequence
```

前端做位运算时会先把 Number 转成 32 位整数，Python 的 int 是任意精度的，所以按协议宽度做掩码和范围限制要显式写出，比如这里的 & 65535 和 & 0xFFFFFFFF。函数用 16 位序列号和 32 位时间戳通过掩码做模空间差值，先排除不合理跨度，再统计 padding，校验媒体时间跨度与线上序列号跨度是否吻合，最后向前回溯指定音频间隔、跳过 padding，得到冗余音频对应的原始序号；None 表示无法可靠推断。顺着这个函数想一想：若 sequence=0、last_sequence=65535，wire_span 会是多少——这正是不能直接用普通减法的原因。

## 三、上行、下行与反馈

- [opus_receive.py](../../services/studio/rtc/opus_receive.py) 中 OpusReorderBuffer 管理乱序、预缓冲；OpusFecDecoder 参与解码和丢包恢复。识别普通媒体包、重复包、迟到或缺失包的差别。
- [video_send.py](../../services/studio/rtc/video_send.py) 的 VideoSendPolicy 根据反馈考虑发送、节奏、关键帧及修复；具体配置参照当前代码。
- RTX/NACK 可将需要重传的包重新请求；FEC 利用冗余恢复部分丢失；关键帧请求用于解码恢复；TWCC 等反馈帮助估计传输状况。每种机制是否实际启用取决于 SDP、项目配置和当前媒体策略。
- [docs/media-integration.md](../media-integration.md)、[docs/protocol-reference.md](../protocol-reference.md) 提供项目协议说明；不要把单一媒体指标当作整个音视频体验。

## 四、诊断练习

| 观察 | 第一层排查 |
| --- | --- |
| offer HTTP 400/503 | API 参数、SDP、容量、连接初始化 |
| ICE/connectionState failed | 候选、路径或握手问题，查看双方连接事件 |
| 已连接，接收包与丢包指标异常 | RTP、RTCP、反馈和网络路径 |
| 媒体包正常增长但视频重复或声音迟到 | 解码、时隙、Renderer、播放缓冲及 Trace |

浏览器调试可结合 getStats() 及连接状态；Studio 的 rtp_snapshot、trace、RTC capture 用于服务端诊断。对累计统计应比较同一流、同一统计类型的增量，结合丢包计数、时间窗与媒体方向。不同统计项不可直接混为一个比率。

项目已提供离线单元测试测试包解析、修复、乱序及发送策略，例如：

```bash
PYTHONPATH=services:tests/unit python -m unittest test_rtp_repair test_rtp_delta
```

无需实际网络即可执行。选择一个断言，先画出输入包序号，再观察期望输出；如果有现成 demo，可对照浏览器统计和项目诊断事件，不需要先部署新环境。

## 五、验收

- [ ] 能预测 DataView/struct 和序列号回绕结果，解释大小端与字段偏移。
- [ ] 能构造、解析简化 RTP 头，处理短输入与说明可选字段边界。
- [ ] 能画出 WebRTC 信令、路径、媒体、编解码和播放的分层流程。
- [ ] 能运行相关离线测试，或使用 demo 统计识别传输丢包与播放问题的不同检查入口。

下一课：SIP 电话接入。
