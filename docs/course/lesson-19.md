# 第 19 课｜WebRTC 与 RTP 媒体传输

> 目标：从第 15 课的信令进一步理解媒体传输、包格式、连接与丢包诊断，掌握 struct 和网络字节序。

## 一、与 JS/TS 的关键差异

| JS/TS | Python |
| --- | --- |
| DataView.getUint16/32(offset, littleEndian) | struct.unpack_from(format, buffer, offset) 返回元组，! 表示网络大端 |
| JS 位运算通常将 Number 转为 32 位整数 | Python int 任意精度，按协议宽度需显式掩码和限制 |
| Buffer/TypedArray/DataView 区分视图和复制 | bytes、bytearray、memoryview 与 struct 可以从 buffer 直接读字段 |
| 浏览器 RTCPeerConnection/getStats 封装媒体连接 | aiortc 提供对应接口，Studio 还安装定制媒体策略与记录诊断 |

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

## 二、WebRTC 分层认知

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

[rtc/connection.py](../../services/studio/rtc/connection.py) 封装 aiortc RTCPeerConnection，提供 connected、trace_fields、rtp_snapshot 和 close，以满足 MediaConnection。第 15 课的 WebRTCAPI 创建它，然后设置远端描述、注册音频输入、输出轨和媒体策略。

## 三、构造和解析 RTP 固定头

标准 RTP 固定头至少 12 字节：版本、padding、extension、CSRC 数量、marker、payload type、序列号、时间戳、SSRC。以下教学代码只接受无 padding、无 extension、无 CSRC 的简化头，但允许后随载荷。完整实现还应正确处理可选字段、扩展长度和边界。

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

## 四、上行、下行与反馈

- [opus_receive.py](../../services/studio/rtc/opus_receive.py) 中 OpusReorderBuffer 管理乱序、预缓冲；OpusFecDecoder 参与解码和丢包恢复。识别普通媒体包、重复包、迟到或缺失包的差别。
- [video_send.py](../../services/studio/rtc/video_send.py) 的 VideoSendPolicy 根据反馈考虑发送、节奏、关键帧及修复；具体配置参照当前代码。
- RTX/NACK 可将需要重传的包重新请求；FEC 利用冗余恢复部分丢失；关键帧请求用于解码恢复；TWCC 等反馈帮助估计传输状况。每种机制是否实际启用取决于 SDP、项目配置和当前媒体策略。
- [docs/media-integration.md](../media-integration.md)、[docs/protocol-reference.md](../protocol-reference.md) 提供项目协议说明；不要把单一媒体指标当作整个音视频体验。

## 五、诊断练习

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

## 六、验收

- [ ] 能预测 DataView/struct 和序列号回绕结果，解释大小端与字段偏移。
- [ ] 能构造、解析简化 RTP 头，处理短输入与说明可选字段边界。
- [ ] 能画出 WebRTC 信令、路径、媒体、编解码和播放的分层流程。
- [ ] 能运行相关离线测试，或使用 demo 统计识别传输丢包与播放问题的不同检查入口。

下一课：SIP 电话接入。
