# 测试与弱网排查

[单元测试](#单元与协议回归) · [Demo 联调](#本机-29500-demo) · [正式部署](#正式部署与弱网) · [音频弱网恢复](#音频弱网恢复)

在仓库根目录使用已安装 Studio 依赖的 Python 环境。固定输入在 `tests/fixtures/` 与 `services/studio/assets/`。

## 单元与协议回归

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=services:tests/unit python -m unittest discover -s tests/unit
```

SIP 的 PCMA RTP/SDES-SRTP 媒体回环由 `tests/unit/test_sip_media.py` 覆盖；带 PJSUA2 的完整 SIP 信令验收见 [SIP 接入](sip.md)。

## 本机 29500 Demo

- **直驱**：用同一个 MP3 检查句首、停顿时的实际画面变化、回传声音与口型。看 `held_video_frames` 和 `longest_video_hold` 区分 RTP 出帧与重复画面。
- **对话**：WebRTC 与 SIP 均使用会话级 FunASR；用三轮示例检查每轮只提交一次，等上一轮播放结束才进入下一轮。用麦克风验证外放安静时无自我打断，插话时停止旧回复并保留句首。
- **切换**：断开直驱后进入对话，对比首轮和后续回复的播放连续性。

对运行中的 Studio 做直驱冒烟：

```bash
PYTHONPATH=services python tests/integration/smoke_direct.py http://127.0.0.1:29500
```

`tests/integration/verify_continuous_reply.py <INT8 XML> <头像目录>` 会启动独立的临时 Studio 和 Renderer，需要可达的 ASR、LLM 和 TTS，支持 `--loopback` 模拟外放。 `tests/integration/bench_wav2lip_direct.py` 使用同样的两个位置参数测实时渲染。

## 中文附和与打断识别

[Easy-Turn 选型与离线测试](reports/easy-turn.md) 记录了同一批 100 条中文录音的量化、硬件和短音频对比。该实验独立于 Demo，尚未接入通话。

## 正式部署与弱网

- [RTP 收发审查和弱网基线](reports/rtp-baseline.md) 提供固定录音的包级测试、隔离 Chrome 测试、复现命令和首轮结果。
- [第二阶段发送策略与对比](reports/rtp-phase2.md) 记录视频分片节奏、重传控制、自动 FEC 的开销和 Chrome 恢复复测。
- [第三阶段 TWCC 与拥塞恢复](reports/rtp-phase3.md) 对比三阶段固定样本及 H.264、VP8 动态限速下的码率、跳帧和冻结。
- `tests/integration/verify_production.py --base <Studio URL>` 使用固定 WAV 验证分句播放与 Opus LBRR。
- `tests/browser/` 包含 Chrome 弱网测试。恢复效果应结合 SDP、RTP 计数、实际媒体与 [诊断日志](diagnostics.md)。
- [历史联调记录](reports/media-integration.md) 仅适用于其标明的环境和测试范围。

服务端首帧指标与浏览器实际播放延迟分开记录。涉及口型或停帧时，同时检查画面和音频。

## 音频弱网恢复

依据当前 [RED/FEC 编解包](../services/studio/rtc/rtp_repair.py)、[媒体修复层](../services/studio/rtc/extended_media.py)、[Opus 接收器](../services/studio/rtc/opus_receive.py)、[PCMA 接收器](../services/studio/rtc/pcma_receive.py)、[编码策略](../services/studio/rtc/codec_policy.py) 和已完成的实际抓包验证。术语解释见 [项目术语表](protocols.md#项目术语表)，协议字段总表见 [网络协议字典](protocols.md)。

### 1. 三种机制分别做什么

| 机制 | 发送端做什么 | 接收端何时使用 | 能否在抓包中看到 |
| --- | --- | --- | --- |
| RED | 当前音频包附带历史编码音频块 | 对应原包缺失、冗余块有效且可确定原序号时，恢复原编码数据 | 能看到外层RED头、块头和冗余数据 |
| Opus带内FEC | Opus编码器在载荷内部加入LBRR恢复信息 | 后续包到达，剩余缺口时长符合条件且含LBRR时，恢复最近缺失音频 | 数据在Opus内部，没有独立RTP PT；需识别LBRR |
| PLC | 无须发送专用包 | 冗余恢复不足时，解码器根据历史状态生成补偿音频 | 没有独立PLC包；从解码日志/统计确认 |

在 Studio 上行接收路径中，RED先恢复编码包，剩余缺口再由Opus解码器选择FEC或PLC；乱序缓冲先等待/整理可用包，避免过早把乱序当丢包。下行由Studio按协商发送RED/Opus FEC，浏览器完成自身接收恢复和缓冲；不能把服务端上行恢复计数当成浏览器下行恢复计数。

RED和Opus FEC可以同时出现在一个包内，统计数量不能相加当作独立网络包总数。是否有冗余、是否成功恢复、用户是否实际听到，是三个不同证据层次。

### 2. RED 实现与触发条件

### 发送

音频RED要求Offer含兼容的audio/red，时钟率匹配主编码且参数包含主PT，并允许audio_red。当前音频发送路径保存上一包的timestamp、主PT、payload，将其传给red_pack：

- 主块为当前Opus等编码数据；历史块保存以前的编码数据
- timestamp offset为当前时间戳减历史时间戳，单位是RTP编码时钟
- 历史块仅在offset为1–16383、块长不超过1023字节时纳入封装
- 外层PT改为协商的RED PT；RED不是等待NACK之后才发送的重传

### 接收

red_unpack提取主块和冗余块。修复层根据冗余块编码计算样本时长，检查offset能被时长整除、跨度不超过48个媒体时长，并结合历史序号、时间戳及padding推算原序号。对应时间戳/序号已交付则不重复恢复；信息不足则跳过。RED头没有原始RTP序号，不能一律用“当前序号减1”代替推算。

成功恢复写red.recovered，含ssrc、sequence、payload_sha256；累计值见repair.summary.red_recovered。这里恢复的是编码负载，随后仍需解码。

### 3. Opus FEC 实现与触发条件

### 发送与协商

STUDIO_OPUS_FEC=1允许本项目的收发策略。发送还要求对端Offer的Opus参数useinbandfec=1；configure_audio_senders为该发送器安装libopus编码器，设置application=voip、fec=1、packet_loss为STUDIO_OPUS_PACKET_LOSS（代码默认10，范围1–100）。

packet_loss是编码器预期丢包百分比，不会主动丢包。开启FEC或在SDP中看到useinbandfec=1，只证明配置/能力，不保证每包都带LBRR，也不证明接收端实际用了FEC。

### 接收

OpusFecDecoder结合序号跨度和RTP时间戳跨度计算缺失样本，排除padding等额外序号影响。对剩余缺口：

1. 推算单个缺失包时长；当它与上一包时长、当前包时长一致时，才尝试从当前包恢复最近缺失段
2. opus_packet_has_lbrr(opus_data, length)==1表示当前编码数据实际带LBRR
3. 调用opus_decode(..., decode_fec=1)取得恢复音频，再正常解码当前音频
4. 多包缺失时，较早缺失部分可能仍用PLC；没有LBRR时，FEC解码调用按libopus约定回退PLC

本实现限制可补偿丢包缺口最多5760样本，即48kHz下120ms；时长/时间戳不合法或缺口过大时重置状态，避免生成无界补偿。不是所有丢包或连续丢包都能恢复。

### 4. PLC 到底如何实现

PLC是Packet Loss Concealment，中文为丢包隐藏/补偿。它生成尽量连续的替代音频，不保证等于丢失的原始声音。

### Opus：复用 libopus 状态

项目负责检测缺口和安排输出，具体补偿交给libopus。关键调用相当于：

```c
opus_decode(decoder, NULL, 0, output, samples, 0)
```

NULL/长度0表示没有可解码数据，samples是要补的每声道样本数。libopus利用已有解码状态生成PCM，不是项目直接复制上一包或固定补零。若decode_fec=1但没有LBRR，也会走库定义的PLC回退。

例如缺20ms，48kHz对应960样本/声道；本项目将较长有效缺口拆成最多960样本一块调用，输出48kHz双声道s16帧，并连续推进PTS。重复/迟到包会被过滤；序号连续而时间戳前进的间隔可按DTX处理，不盲目补成丢包。

PLC在后续包到达、解码器发现缺口时触发；这段实现不是独立定时器，也不会向网络发送“PLC包”。日志plc_frames/plc_samples分别累计补偿帧与样本数；fec_frames另计。

### PCMA：项目自己的波形补偿

STUDIO_PCMA_PLC控制PCMA接收补偿。PcmaPlcDecoder在8kHz单声道下保存最近320样本（40ms）历史：

- 检查RTP序号和时间戳识别短缺口；大于960样本（120ms）的丢包缺口或不连续时间戳会重置
- 历史足够时，在20–160样本的周期候选中寻找波形误差最小的周期；不足时使用已有短片段，无历史则用零
- 重复该周期填补，乘max(0,1-i/480)衰减，约60ms后降为零
- 正常音频恢复时，前最多40样本（5ms）与预测延续波形渐变衔接
- 写audio.pcma.plc及plc_frames/plc_samples；不是Opus FEC，也不声称是完整G.711 Appendix I实现

### 5. Wireshark：第3包和第195包怎么看

以下包号仅对应原会话 **86eef532595849588739b48fd217db80** 的media.pcapng，不能与后文RTX测试抓包混用。

先过滤：

```text
frame.number == 3 || frame.number == 195
```

若只有UDP，先根据manifest将对应UDP端口“解码为/RTP”；本文件RTP合成端口为5004/6004，RTCP为5005/6005。若RTP仍未展开RED，在“解码为/Decode As”中增加RTP Payload Type映射：

- 63 → RFC 2198 / Redundant Audio Data（rtp_rfc2198）
- 111 → Opus

本机TShark已实际验证可用的等效命令：

```bash
tshark -r media.pcapng -d rtp.pt==63,rtp_rfc2198 -d rtp.pt==111,opus -Y 'frame.number == 3 || frame.number == 195' -V
```

展开RFC 2198: Redundant Audio Data中的块头：

| 字段/位置 | 第3包 | 第195包 | 能说明什么 |
| --- | --- | --- | --- |
| 外层RTP PT | 63 | 63 | 结合本次SDP识别为RED，PT不是跨会话固定值 |
| RTP Sequence number | 6510 | 6584 | 当前线路包序号，不是RED内部旧包序号 |
| 冗余块Follow（rtp.follow） | Set/1 | Set/1 | 后面还有块头；单看此位不能证明冗余内容有效 |
| 冗余块PT | 111 | 111 | 旧音频块按本次SDP解释为Opus |
| Timestamp offset（rtp.timestamp-offset） | 960 | 960 | 960/48000=20ms，即前20ms音频 |
| Block length（rtp.block-length） | 99字节 | 85字节 | 实际旧编码音频块长度 |
| 最后块头Follow/PT | Not set/0，PT111 | Not set/0，PT111 | 最后为当前主音频块 |
| 当前主Opus长度 | 85字节 | 84字节 | 不含RED头及前面的旧音频块 |
| RED载荷开头 | ef 0f 00 63 6f | ef 0f 00 55 6f | ef含F=1/PT111；最后6f含F=0/PT111；中间打包offset与length |

**非零offset、非零length及随后确实存在的块字节共同证明有RED冗余**，不能只看PT63。解码后rtp.p_type可能显示外层和内部多个值，应在详情中区分外层RTP头与RED块头。

### 哪些字段能证明 Opus FEC

这两包的Opus TOC.config均为15（Hybrid、20ms），TOC.C=0表示一个Opus帧；这些字段**都不是FEC存在证明**。本机Wireshark只显示TOC、Frame Data等，没有直接展开LBRR标志，不能凭“20ms”“两个Opus展开项”或某个裸字节猜FEC。

已对RED解封装后的**当前主Opus负载**调用项目同一libopus检测：

| 包号 | opus_packet_has_lbrr结果 | 结论 |
| --- | --- | --- |
| 3 | 0 | 有RED历史块，但当前主Opus没有LBRR |
| 195 | 1 | 有RED历史块，当前主Opus同时含带内FEC |

两个Opus展开项来自RED旧块与主块，不等于检测到Opus FEC。实际检测步骤是：

```python
primary_pt, opus_data, blocks = red_unpack(rtp_packet.payload)
has_fec = opus_library().opus_packet_has_lbrr(opus_data, len(opus_data)) == 1
```

此片段依赖项目的red_unpack/opus_library及已解析RTP对象；不要把整包或带RED头的数据直接传给libopus。检测到LBRR证明“带恢复信息”，实际是否使用仍须看解码日志。

### 6. 原抓包中的实际恢复证据

同一原会话记录：

| 证据 | 实际结果 |
| --- | --- |
| 含历史块的RED | 上行1920包、下行1914包 |
| 当前主Opus含LBRR | 上行1233包、下行319包；包括模拟丢弃前被记录的包，不等于成功接收数 |
| RED成功恢复 | repair.summary中上行red_recovered=301 |
| Opus FEC成功恢复 | audio.decoder.summary中fec_frames=36 |
| PLC补偿 | plc_frames=34、plc_samples=32640；48kHz下约680ms补偿音频，不是34个网络包 |

已做负载哈希关联的例子：第166包、序号6576在模拟点被丢弃；第172包、序号6577携带它的RED冗余。冗余编码负载与原包主音频完全一致，red.recovered日志确认恢复6576。抓包在模拟丢弃前记录，因此“原包也在pcap里”不表示它实际进入解码器。

本次实际音频为Opus，没有PCMA媒体流；不能用这些记录证明PCMA PLC已执行。乱序缓冲与PLC都是本地处理过程，没有可按PT筛出的独立网络包。

### 7. 为什么原抓包没有 NACK/RTX，以及视频实测对照

原会话只有audio.loss.configured：上行音频随机丢包20%；没有video.loss.configured。该次音频SDP未协商NACK/音频RTX，视频虽协商RTX却没有注入视频丢包。音频依靠RED/FEC/PLC，不能由“无RTX包”推出视频重传坏了。

另一次真实Chrome验证会话 **c611b255f08841d6a9113bd765e08dd4**：18秒、VP8、仅视频下行随机丢包20%，关闭额外RED/FEC/TWCC扩展，保留原生NACK/RTX；仅改变该测试连接参数，没有修改服务默认值。

| 项目 | 实测 |
| --- | --- |
| NACK请求 | 88包，请求86个不同原序号 |
| RTX发送尝试 | 103包，其中13包也被模拟丢弃 |
| RTX接收 | 浏览器retransmittedPacketsReceived=90，与未被模拟丢弃的RTX数一致 |
| 数据完整性 | 所有RTX去掉OSN后的负载与对应原包一致，均有先前NACK |
| 实际显示 | 至少68个完整丢失帧的时间戳，随后出现在浏览器呈现回调中；关闭FEC使本次恢复证据明确归于RTX |
| 浏览器视频状态 | 450帧解码，25fps，freezeCount=0；不是公网弱网的通用性能保证 |

本次RTX抓包的对应链路：

| 包号 | 字段与含义 |
| --- | --- |
| 281 | 原VP8 PT96、SSRC 0x4988784d、序号1912；发送尝试被模拟丢弃 |
| 288 | 浏览器NACK：RTCP PT205、FMT1、PID1912、BLP0 |
| 289 | RTX PT97、SSRC 0xaa22a969、自身序号3132；载荷前两字节0778即原序号1912 |
| 验证 | 去掉RTX前2字节后，编码负载及RTP时间戳匹配原包；浏览器实际呈现该时间戳 |

RTX自身序号不应与原序号比较；应按SDP apt=96、FID的主/RTX SSRC映射，以及载荷OSN关联。请求次数与RTX次数不必相等，重试可再次请求同一个序号，RTX本身也可能丢失。

Wireshark过滤：

```text
rtcp.pt == 205 && rtcp.rtpfb.fmt == 1
rtp.p_type == 97
frame.number == 281 || frame.number == 288 || frame.number == 289
```

三行分别独立使用，PT97只适用于本次协商。RTCP PT205/FMT15是TWCC反馈，不是NACK；视频FlexFEC PT53也不是RTX。原抓包的247个FlexFEC包和617个TWCC反馈不能计作重传。

### 8. 证据位置与排查顺序

本机产物不纳入源码交付，字段/包号结论已写在本文：

- 原抓包音频分析：.local/pcap-analysis/86eef532595849588739b48fd217db80/audio-repair-analysis.json
- RTX浏览器统计与证明：.local/rtx-validation/browser-result.json、rtx-proof.json
- RTX抓包与协商日志：.local/rtx-validation/capture/rtc/；同目录上层有studio-c611b255f08841d6a9113bd765e08dd4.zip

排查时先核对会话/SDP和丢包target，再区分“配置允许”“包中携带”“接收端实际恢复”“浏览器实际呈现”。使用manifest检查抓包截断/丢记录；使用signaling.jsonl确认模拟丢弃。不要把服务端加密前的发送尝试记录直接当作对端成功接收，也不要把PLC或缓冲行为当作网络报文。
