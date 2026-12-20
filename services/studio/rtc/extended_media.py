# 根据 Offer 为每条连接协商 RED/FEC 与 transport-cc 扩展
# 原生 aiortc 编解码器只看到主编码，线路包装层负责修复包、RTX、重复过滤和网络统计衔接
"""按 Offer 协商的每连接 RED/FEC 与传输级反馈

功能：按 Offer 协商每连接的 RED/FEC 与 TWCC 传输反馈，包装 aiortc 编解码层。
上游：api/webrtc.py。
下游：rtc/opus_receive.py、rtc/repair_packetizer.py、rtc/rtp_repair.py、rtc/twcc.py、rtc/video_send.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import copy  # 标准库 copy：深浅拷贝
import hashlib  # 标准库 hashlib：哈希摘要
import secrets  # 标准库 secrets：安全随机数
import struct  # 标准库 struct：二进制打包/解包
from collections import OrderedDict  # 标准库 collections：容器类型
from dataclasses import dataclass  # 标准库 dataclasses：数据类

from aiortc import RTCSessionDescription, clock  # 第三方 aiortc：WebRTC 协议实现
from aiortc.rtcrtpparameters import RTCRtcpFeedback, RTCRtpParameters  # 第三方 aiortc：WebRTC 协议实现
from aiortc.rtcrtpreceiver import StreamStatistics  # 第三方 aiortc：WebRTC 协议实现
from aiortc.rtp import HeaderExtensionsMap, RtcpPacket, RtpPacket, is_rtcp, wrap_rtx  # 第三方 aiortc：WebRTC 协议实现
from aiortc.sdp import GroupDescription, SessionDescription, SsrcDescription  # 第三方 aiortc：WebRTC 协议实现

from .opus_receive import opus_library  # 项目内：Opus 接收与 FEC
from .repair_packetizer import reserve_repair_space  # 项目内：修复包预留空间
from .rtp_repair import FecCache, fec_pack, red_pack, red_sequence, red_unpack  # 项目内：RED/FEC 编解码原语
from .twcc import TwccState, rtcp_parts  # 项目内：TWCC 反馈状态与 RTCP 拆包
from .video_send import VideoSendPolicy  # 项目内：视频发送策略 VideoSendPolicy

TWCC = "http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01"
AUX = {"audio/red", "video/red", "video/ulpfec", "video/flexfec-03"}


# 连接级修复选项；实际启用能力还受 Offer 中的编码与扩展支持约束
# dataclass 自动生成构造方法等；frozen=True 使选项实例创建后不可直接修改
@dataclass(frozen=True)
class RepairOptions:
    video_fec: str = "auto"
    audio_red: bool = True
    twcc: bool = True

    # 解析外部参数并限制允许字段、类型及取值，缺省输入返回默认选项
    @classmethod
    def parse(cls, value):
        if value is None:
            return cls()
        if not isinstance(value, dict) or set(value) - {"video_fec", "audio_red", "twcc"}:
            # 说明：RTP 修复选项无效
            raise ValueError("RTP repair options invalid")
        # **value 将字典的键值展开成构造方法的命名参数
        result = cls(**value)
        if result.video_fec not in ("auto", "off", "ulpfec", "flexfec"):
            # 说明：未知的视频 FEC 模式
            raise ValueError("Unknown video FEC mode")
        if type(result.audio_red) is not bool or type(result.twcc) is not bool:
            # 说明：RED 与 TWCC 的开关必须是布尔值
            raise ValueError("RED/TWCC flags must be boolean")
        return result


# 单条媒体的协商结果、修复 SSRC、线路历史和恢复缓存
class MediaContext:
    # 每条音频或视频 transceiver（收发器）拥有独立的编解码协商信息和修复状态
    def __init__(self, transceiver, remote, options, emit):
        self.transceiver, self.remote, self.emit = transceiver, remote, emit
        self.sender, self.receiver = transceiver.sender, transceiver.receiver
        # primary 指实际媒体编解码，RED 是冗余封装，ULPFEC/FlexFEC 是前向纠错，RTX 是重传封装
        self.primary = transceiver._codecs[0]
        self.red = self.ulp = self.flex = None
        # 用 MIME 类型索引 Offer（对端提出的媒体能力）中的编码选项
        peer = {c.mimeType: c for c in remote.rtp.codecs}
        # 音频冗余需要双方支持对应的RED、相同的时钟频率且对方列出的主载荷匹配
        if transceiver.kind == "audio" and options.audio_red:
            red = peer.get("audio/red")
            if (
                red
                and red.clockRate == self.primary.clockRate
                and any(str(self.primary.payloadType) in key.split("/") for key in red.parameters)
            ):
                self.red = copy.deepcopy(red)
        # 视频自动模式下优先选择 FlexFEC，条件不足时再尝试 RED 结合 ULPFEC
        if transceiver.kind == "video":
            mode = options.video_fec
            if mode in ("auto", "flexfec") and "video/flexfec-03" in peer:
                self.flex = copy.deepcopy(peer["video/flexfec-03"])
            elif mode in ("auto", "ulpfec") and "video/red" in peer and "video/ulpfec" in peer:
                self.red = copy.deepcopy(peer["video/red"])
                self.ulp = copy.deepcopy(peer["video/ulpfec"])
        auxiliaries = [c for c in (self.red, self.ulp, self.flex) if c]
        # 复制协商对象后再修改，避免修改共享的原编解码参数
        transceiver._codecs = copy.deepcopy(transceiver._codecs)
        # 线路传输层选择 RED，而原生编码器仍然直接接收 Opus 数据
        if transceiver.kind == "audio" and self.red:
            transceiver._codecs.insert(0, self.red)
        else:
            transceiver._codecs += auxiliaries
        # RTX 的 apt 参数指明该重传类型对应的原始 PT
        for c in remote.rtp.codecs:
            if c.mimeType == "video/rtx" and self.red and c.parameters.get("apt") == self.red.payloadType:
                transceiver._codecs.append(copy.deepcopy(c))
        # TWCC 传输级拥塞控制要求对端同时支持 RTP 头扩展和 RTCP 反馈
        if options.twcc:
            extension = next((e for e in remote.rtp.headerExtensions if e.uri == TWCC), None)
            if extension and any(f.type == "transport-cc" for c in remote.rtp.codecs for f in c.rtcpFeedback):
                if not any(e.uri == TWCC for e in transceiver._headerExtensions):
                    transceiver._headerExtensions.append(copy.deepcopy(extension))
                for c in transceiver._codecs:
                    other = next((r for r in remote.rtp.codecs if r.payloadType == c.payloadType), None)
                    feedback = RTCRtcpFeedback(type="transport-cc")
                    if other and feedback in other.rtcpFeedback and feedback not in c.rtcpFeedback:
                        c.rtcpFeedback.append(feedback)
        # RTP 扩展的编号由会话协商，map 用来按这些编号解析或序列化数据包
        self.map = HeaderExtensionsMap()
        self.map.configure(RTCRtpParameters(headerExtensions=transceiver._headerExtensions))
        self.twcc = any(e.uri == TWCC for e in transceiver._headerExtensions)
        self.codecs = {c.payloadType: c for c in transceiver._codecs}
        # SSRC 是媒体源标识，FlexFEC 使用独立的随机 SSRC，与主媒体、RTX 区分
        self.fec_ssrc = secrets.randbits(32) or 1
        while self.fec_ssrc in (self.sender._ssrc, self.sender._rtx_ssrc):
            self.fec_ssrc = secrets.randbits(32)
        self.sender._repair_ssrc = self.fec_ssrc
        self.fec_sequence = secrets.randbelow(32768)
        # offset 用于补偿带内修复包额外占用的主媒体序号
        self.offset = 0
        self.peer_loss = 0.0
        # group 存放等待生成校验数据的原包，previous_audio 保存前一音频块供RED使用
        self.group = []
        self.previous_audio = None
        # history 用于按序号重传，cache 用于FEC恢复，delivered 用于去重，padding 记录填充包
        self.history = OrderedDict()
        self.cache = FecCache()
        self.delivered = OrderedDict()
        self.padding = OrderedDict()
        self.audio_timestamps = OrderedDict()
        self.last_audio = None
        self.stats = dict(
            red_sent=0, red_received=0, red_recovered=0, fec_sent=0, fec_received=0, fec_recovered=0
        )
        # 查找线路上实际适用的 RTX 类型，RED 被协商时以 RED 的 PT 为目标，否则为主媒体
        self.wire_rtx = next(
            (
                c.payloadType
                for c in transceiver._codecs
                if c.mimeType == "video/rtx"
                and c.parameters.get("apt")
                == (self.red.payloadType if self.red else self.primary.payloadType)
            ),
            None,
        )
        emit(
            "repair.negotiated",
            mid=transceiver.mid,
            codec=self.primary.mimeType,
            red_pt=self.red.payloadType if self.red else None,
            ulpfec_pt=self.ulp.payloadType if self.ulp else None,
            flexfec_pt=self.flex.payloadType if self.flex else None,
            twcc=self.twcc,
        )
        # 预留修复封装的包长度空间，避免加入FEC后超出原发送包大小限制
        if self.flex or self.ulp:
            reserve_repair_space(self.sender, self.primary.mimeType)
        self.video = None
        if transceiver.kind == "video":
            self.video = VideoSendPolicy(options.video_fec == "auto", self.sender._send_keyframe)
            original_frame = self.sender._next_encoded_frame
            last_bitrate = None

            # 用嵌套协程包装原编码方法，在编码前可按照拥塞策略主动跳帧
            async def encoded(parameters):
                # nonlocal 表示修改外层 __init__ 内定义的 last_bitrate，而不是在此函数新建同名局部变量
                nonlocal last_bitrate
                # 限流时仍读取一帧消耗上游数据，但不编码、不发送它
                if self.sender.track is not None and self.video.skip_frame():
                    await self.sender.track.recv()
                    return None
                frame = await original_frame(parameters)
                # 通过 aiortc 内部编码器对象读取当前目标码率与实际码率，用于发送策略和诊断
                encoder = self.sender._RTCRtpSender__encoder
                if frame is not None:
                    self.video.start_frame(frame.payloads, getattr(encoder, "target_bitrate", None))
                codec = getattr(encoder, "codec", None)
                bitrate = getattr(codec, "bit_rate", None)
                if bitrate is not None and bitrate != last_bitrate:
                    self.emit(
                        "video.encoder.bitrate",
                        mid=transceiver.mid,
                        codec=self.primary.mimeType,
                        encoded_bitrate=bitrate,
                        target_bitrate=getattr(encoder, "target_bitrate", None),
                    )
                    last_bitrate = bitrate
                return frame

            # 将包装后的方法挂到 sender 上，原有编码操作由上述协程转调
            self.sender._next_encoded_frame = encoded
        # 必须在原生 send/receive 看到协商参数之前剔除辅助编码，封装仍在线路层完成
        self._native_parameters()

    # 过滤扩展辅助编码，让原生编解码器只处理实际媒体编码参数
    def _native_parameters(self):
        self.sender.send = self._filter_codecs(self.sender.send)
        self.receiver.receive = self._filter_codecs(self.receiver.receive)

    def _filter_codecs(self, original):
        # 闭包保存原方法，先过滤辅助编码，再将参数交回原生 aiortc
        async def apply_primary_codecs(parameters):
            parameters = copy.copy(parameters)
            codecs = []
            for codec in parameters.codecs:
                if codec.mimeType in AUX:
                    continue
                if (
                    codec.mimeType == "video/rtx"
                    and self.red
                    and codec.parameters.get("apt") == self.red.payloadType
                ):
                    continue
                codecs.append(codec)
            parameters.codecs = codecs
            return await original(parameters)

        return apply_primary_codecs

    # 按协商扩展序列化 RTP；校验计算时可将易变发送时间和传输序号归零
    def packet_bytes(self, packet, zero=False):
        # FEC 校验时将发送时刻、TWCC 序号等每次发送可能变化的扩展置零，以便双方得到一致校验数据
        if zero:
            packet = copy.deepcopy(packet)
            for key in ("abs_send_time", "transport_sequence_number", "transmission_offset"):
                if getattr(packet.extensions, key) is not None:
                    setattr(packet.extensions, key, 0)
        return packet.serialize(self.map)


# 按共享 transport 汇总媒体上下文，并管理收发包装及反馈任务生命周期
class ExtendedMedia:
    def __init__(self, pc, offer, options, diagnostics=None):
        self.pc = pc
        # 诊断对象不存在时使用空回调，因此其余代码可直接调用 self.emit
        self.emit = diagnostics.event if diagnostics else (lambda *a, **k: None)
        # 解析 SDP Offer，按 MID（媒体段标识）把对端媒体与本地收发器配对
        remote = {m.rtp.muxId: m for m in SessionDescription.parse(offer).media}
        self.contexts = [
            MediaContext(transceiver, remote[transceiver.mid], options, self.emit)
            for transceiver in pc.getTransceivers()
            if transceiver.mid in remote
        ]
        # 音频和视频可以共享 transport，一个传输级序号状态应覆盖共享的传输链路
        self.by_transport = {}
        for context in self.contexts:
            self.by_transport.setdefault(context.sender.transport, []).append(context)
        self.states = {
            transport: TwccState(self.emit)
            for transport, contexts in self.by_transport.items()
            if any(c.twcc for c in contexts)
        }
        self.tasks = []
        self.closed = False
        original_close = pc.close

        # 取消并等待反馈任务，关闭原连接后输出各媒体的修复统计
        # 保存原 close 方法并包装，先清理本模块的反馈任务，再调用原连接关闭方法
        async def close():
            if self.closed:
                return await original_close()
            self.closed = True
            for task in self.tasks:
                task.cancel()
            # gather 等待已取消任务退出，return_exceptions=True 避免取消异常提前打断清理
            await asyncio.gather(*self.tasks, return_exceptions=True)
            try:
                await original_close()
            finally:
                for context in self.contexts:
                    self.emit("repair.summary", mid=context.transceiver.mid, **context.stats)
                    if context.video:
                        self.emit("video.send.summary", mid=context.transceiver.mid, **context.video.stats)

        pc.close = close

    # 在 SDP Answer 中补充 FlexFEC 的独立 SSRC 和 FEC-FR 关联
    def answer(self, description):
        # 将本地 Answer 解析为可修改的 SDP，再补充独立纠错流与主视频流之间的关联
        parsed = SessionDescription.parse(description.sdp)
        for context in self.contexts:
            if not context.flex:
                continue
            media = next(m for m in parsed.media if m.rtp.muxId == context.transceiver.mid)
            cname = media.ssrc[0].cname
            media.ssrc.append(SsrcDescription(ssrc=context.fec_ssrc, cname=cname))
            media.ssrc_group.append(
                GroupDescription(semantic="FEC-FR", items=[context.sender._ssrc, context.fec_ssrc])
            )
        return RTCSessionDescription(sdp=str(parsed), type=description.type)

    # 按 transport 安装 RTP 修复与 TWCC 接收包装，其他 RTCP 继续交给原处理器
    def install_receive(self):
        for transport, contexts in self.by_transport.items():
            self._install_receiver(transport, contexts)

    def _install_receiver(self, transport, contexts):
        # 保留 aiortc 原方法引用，以便包装后处理自身功能并把其余数据交回原方法
        original_rtp = transport._handle_rtp_data
        original_rtcp = transport._handle_rtcp_data

        async def rtp(data, arrival_time_ms):
            try:
                await self.receive_rtp(transport, contexts, data, arrival_time_ms, original_rtp)
            # 捕获报文格式错误并写诊断，避免一个损坏的数据包破坏接收流程
            except (ValueError, IndexError, struct.error) as error:
                self.emit("repair.packet.error", detail=str(error))

        async def rtcp(data):
            other = []
            try:
                for raw in rtcp_parts(data):
                    # RTCP 类型205、反馈格式15是这里处理的TWCC消息
                    if raw[1] == 205 and raw[0] & 31 == 15 and transport in self.states:
                        state = self.states[transport]
                        samples = state.loss_samples
                        # 使用对端到达时间反馈估算网络状态，并将丢包比例及临时码率预算传给视频策略
                        state.consume(raw, [c.sender for c in contexts if c.video and c.twcc])
                        if state.loss_samples != samples:
                            for context in contexts:
                                if context.video and context.twcc:
                                    context.video.feedback(state.last_loss)
                                    context.video.budget, context.video.budget_until = (
                                        state.video_budget,
                                        state.budget_until,
                                    )
                    else:
                        # 类型200和201的发送/接收报告也携带媒体级丢包信息，作为视频策略的另一依据
                        if raw[1] in (200, 201):
                            for report in RtcpPacket.parse(raw):
                                for item in getattr(report, "reports", []):
                                    for context in contexts:
                                        if item.ssrc == context.sender._ssrc:
                                            context.peer_loss = item.fraction_lost / 256
                                            if context.video:
                                                context.video.feedback(context.peer_loss)
                        other.append(raw)
            except (ValueError, IndexError, struct.error) as error:
                self.emit("twcc.packet.error", detail=str(error))
                return
            # 未消费的控制报文重新拼接，再交由 aiortc 处理
            if other:
                await original_rtcp(b"".join(other))

        transport._handle_rtp_data = rtp
        transport._handle_rtcp_data = rtcp

    # 安装媒体封装、线路历史重传与周期反馈任务，保持修复层的调用顺序
    def install_send(self):
        for transport, contexts in self.by_transport.items():
            self._install_sender(transport, contexts)

    def _install_sender(self, transport, contexts):
        wire = transport._send_rtp

        # 包装线路发送入口，RTCP 控制包直接通过，RTP 媒体包按 SSRC 匹配收发上下文
        async def send(data):
            if is_rtcp(data):
                return await wire(data)
            packet = RtpPacket.parse(data, transport._rtp_header_extensions_map)
            context = next((c for c in contexts if packet.ssrc in (c.sender._ssrc, c.sender._rtx_ssrc)), None)
            if context is None:
                return await wire(data)
            await self.send_rtp(transport, context, packet, wire)

        transport._send_rtp = send
        for context in contexts:
            if not (context.video or context.red):
                continue
            self._install_retransmission(transport, context, wire)
        if transport in self.states:
            # 共享传输启用TWCC时启动每100毫秒反馈一次的后台协程
            self.tasks.append(asyncio.create_task(self._feedback_loop(transport, contexts, wire)))

    def _install_retransmission(self, transport, context, wire):
        async def retransmit(sequence):
            # 根据对端请求的序号查询实际发送过的包，视频先按策略判断是否允许重传
            raw = context.history.get(sequence)
            if context.video and not context.video.allow_retry(
                sequence, len(raw) + 2 if raw else 0, context.sender._RTCRtpSender__rtt
            ):
                return
            if raw is None:
                return
            packet = RtpPacket.parse(raw, context.map)
            # 把 RTX 的 apt 与主媒体对应起来；修复包保留 RED
            if context.red and packet.payload_type == context.red.payloadType:
                pt, payload, _ = red_unpack(packet.payload)
                if pt == context.primary.payloadType:
                    packet.payload_type, packet.payload = pt, payload
            # RTX 使用独立序号、SSRC和载荷类型；对应原包序号由 wrap_rtx 写入重传载荷
            rtx_pt = next(
                (
                    c.payloadType
                    for c in context.transceiver._codecs
                    if c.mimeType == "video/rtx" and c.parameters.get("apt") == packet.payload_type
                ),
                None,
            )
            if rtx_pt is not None:
                packet = wrap_rtx(
                    packet,
                    payload_type=rtx_pt,
                    sequence_number=context.sender._RTCRtpSender__rtx_sequence_number,
                    ssrc=context.sender._rtx_ssrc,
                )
                context.sender._RTCRtpSender__rtx_sequence_number = (packet.sequence_number + 1) & 65535
            # 直接重发线路历史，刷新传输级序号和发送时间，不重复生成冗余。
            await self._wire(transport, context, packet, wire)

        context.sender._retransmit = retransmit

    # 发送前刷新传输级序号，再按本媒体扩展映射序列化到原发送函数
    async def _wire(self, transport, context, packet, wire):
        if context.video and packet.extensions.abs_send_time is not None:
            packet.extensions.abs_send_time = (clock.current_ntp_time() >> 14) & 0xFFFFFF
        # 每次实际发送尝试都分配新的传输级序号，用于网络反馈匹配
        if context.twcc and transport in self.states:
            packet.extensions.transport_sequence_number = self.states[transport].sent_packet(
                len(packet.payload) + 32, primary_video=False
            )
        await wire(packet.serialize(context.map))

    # 包装 RED 并记录线路包，在完整视频帧边界生成适量 FEC 修复包
    async def send_rtp(self, transport, context, packet, wire):
        # 只有本地主媒体包参与冗余与校验生成，其余包直接经线路包装发送
        if packet.ssrc != context.sender._ssrc or packet.payload_type != context.primary.payloadType:
            return await self._wire(transport, context, packet, wire)
        # 带内ULPFEC占用了原媒体序号空间，需要给后续主包加上累计偏移
        packet.sequence_number = (packet.sequence_number + context.offset) & 65535
        if context.video:
            # pace 根据包大小和码率节奏安排视频包发送，避免一帧的所有包瞬间集中发送
            await context.video.pace(len(packet.payload) + 32)
            if packet.extensions.abs_send_time is not None:
                packet.extensions.abs_send_time = (clock.current_ntp_time() >> 14) & 0xFFFFFF
        if context.twcc:
            packet.extensions.transport_sequence_number = self.states[transport].sent_packet(
                len(packet.payload) + 32, primary_video=bool(context.video)
            )
        parity = 0
        if context.flex or context.ulp:
            # 基于对端报告的丢包比例与TWCC丢包估计，选择生成校验方程的数量
            loss = max(context.peer_loss, self.states[transport].last_loss if transport in self.states else 0)
            parity = context.video.parity_rows(loss)
            if not parity:
                context.group.clear()
        # 包装RED之前保存主包的校验输入，发送时间、传输序号等动态字段已归零
        source = context.packet_bytes(packet, zero=True) if parity else None
        original_length = len(packet.payload)
        if context.red:
            # 音频RED附带上一音频块及时间戳差，接收端可用它恢复前一个丢失的数据包
            previous = []
            if context.transceiver.kind == "audio" and context.previous_audio:
                timestamp, pt, payload = context.previous_audio
                previous = [(pt, (packet.timestamp - timestamp) & 0xFFFFFFFF, payload)]
            original = packet.payload
            packet.payload = red_pack(packet.payload_type, packet.payload, previous)
            packet.payload_type = context.red.payloadType
            if context.transceiver.kind == "audio":
                context.previous_audio = (packet.timestamp, context.primary.payloadType, original)
            context.stats["red_sent"] += 1
        raw = packet.serialize(context.map)
        # 缓存线路上实际使用的序号和数据，用于之后的 NACK 重传请求
        context.history[packet.sequence_number] = raw
        if context.video:
            context.video.remember(packet.sequence_number)
        while len(context.history) > VideoSendPolicy.HISTORY:
            context.history.popitem(last=False)
        await wire(raw)
        context.sender._RTCRtpSender__octet_count += len(packet.payload) - original_length
        if parity:
            context.group.append(source)
            context.group = context.group[-32:]
            # 只在视频帧结束 marker 之后插入带内修复包，避免同一帧被额外序号切断
            # 积累至少4个原包并到达完整帧结束位置后，才生成FEC
            if len(context.group) >= 4 and packet.marker:
                group = context.group
                context.group = []
                rows = []
                # 将原包按4个为一组，双校验时按奇偶位置拆分，两次连续丢包有机会分到不同方程
                for start in range(0, len(group), 4):
                    window = group[start : start + 4]
                    rows.extend([window[::2], window[1::2]] if parity == 2 and len(window) > 1 else [window])
                for i, row in enumerate(rows):
                    repair = fec_pack(row, flex=bool(context.flex))
                    # FlexFEC 使用独立修复SSRC和独立序号；ULPFEC使用主流SSRC和额外占用的序号
                    fec = RtpPacket(
                        payload_type=context.flex.payloadType if context.flex else context.red.payloadType,
                        sequence_number=context.fec_sequence
                        if context.flex
                        else (packet.sequence_number + 1 + i) & 65535,
                        timestamp=packet.timestamp,
                        ssrc=context.fec_ssrc if context.flex else packet.ssrc,
                        payload=repair,
                    )
                    fec.extensions.mid = packet.extensions.mid
                    if context.flex:
                        context.fec_sequence = (context.fec_sequence + 1) & 65535
                    else:
                        fec.payload = red_pack(context.ulp.payloadType, repair)
                        # ULPFEC 每发送一个修复包都要推进主媒体的序号偏移
                        context.offset += 1
                    await context.video.pace(len(fec.payload) + 32)
                    context.stats["fec_sent"] += 1
                    # 带内修复包也要保存在重传历史中，并把字节和包数计入发送统计
                    if not context.flex:
                        context.history[fec.sequence_number] = fec.serialize(context.map)
                        context.video.remember(fec.sequence_number, media=False)
                        context.sender._RTCRtpSender__packet_count += 1
                        context.sender._RTCRtpSender__octet_count += len(fec.payload)
                    while len(context.history) > VideoSendPolicy.HISTORY:
                        context.history.popitem(last=False)
                    await self._wire(transport, context, fec, wire)

    # 定位媒体上下文，识别填充、RTX、RED 与 FEC，将主媒体和恢复包交付接收器
    async def receive_rtp(self, transport, contexts, data, arrival, original):
        packet = RtpPacket.parse(data, transport._rtp_header_extensions_map)
        # 先按PT找候选媒体，再优先根据SSRC、其次MID确定属于哪个上下文
        candidates = [c for c in contexts if packet.payload_type in c.codecs]
        context = next(
            (c for c in candidates if any(item.ssrc == packet.ssrc for item in c.remote.ssrc)),
            next(
                (c for c in candidates if packet.extensions.mid == c.transceiver.mid),
                candidates[0] if len(candidates) == 1 else None,
            ),
        )
        if context is None:
            return await original(data, arrival_time_ms=arrival)
        packet = RtpPacket.parse(data, context.map)
        if not context.receiver._RTCRtpReceiver__started:
            return
        # 空载荷可能是浏览器用于测带宽的填充包，应统计到达但不交给音频解码器
        if not packet.payload:
            # Chrome 的带宽探测可能使用 RED 的 PT 并带 RTP 填充，但没有 RED 头
            if packet.extensions.transport_sequence_number is not None and transport in self.states:
                self.states[transport].received(packet.extensions.transport_sequence_number)
            context.padding[(packet.ssrc, packet.sequence_number)] = True
            while len(context.padding) > 512:
                context.padding.popitem(last=False)
            context.delivered[(packet.ssrc, packet.sequence_number)] = True
            while len(context.delivered) > 512:
                context.delivered.popitem(last=False)
            streams = context.receiver._RTCRtpReceiver__remote_streams
            if packet.ssrc not in streams:
                streams[packet.ssrc] = StreamStatistics(context.primary.clockRate)
            streams[packet.ssrc].add(packet)
            # 音频抖动缓冲需要跳过填充序号，避免误判为一个缺失音频帧
            buffer = getattr(context.receiver, "_audio_recovery_buffer", None)
            if context.transceiver.kind == "audio" and buffer is not None:
                frame = buffer.skip_sequence(packet.ssrc, packet.sequence_number)
                if frame is not None:
                    frame.timestamp = context.receiver._RTCRtpReceiver__timestamp_mapper.map(frame.timestamp)
                    codec = context.receiver._RTCRtpReceiver__codecs[frame.payload_type]
                    context.receiver._RTCRtpReceiver__decoder_queue.put((codec, frame))
            return
        # 用于测试的丢包注入发生在修复前，让RED/FEC可以真正尝试恢复被丢弃的主包
        if context.transceiver.kind == "audio":
            drop = getattr(context.receiver, "_loss_before_repair", None)
            if drop:
                candidate = copy.deepcopy(packet)
                if context.red and packet.payload_type == context.red.payloadType:
                    pt, payload, _ = red_unpack(packet.payload)
                    candidate.payload_type, candidate.payload = pt, payload
                if drop(candidate):
                    return
        if packet.extensions.transport_sequence_number is not None and transport in self.states:
            self.states[transport].received(packet.extensions.transport_sequence_number)
        # 识别RTX重传包，按SDP中的FID关联找到主媒体SSRC
        codec = context.codecs.get(packet.payload_type)
        if codec and codec.mimeType == "video/rtx":
            if len(packet.payload) < 2:
                return
            group = next(
                (
                    g
                    for g in context.remote.ssrc_group
                    if g.semantic == "FID" and len(g.items) == 2 and int(g.items[1]) == packet.ssrc
                ),
                None,
            )
            if group is None:
                return
            # 恢复原包SSRC和嵌在RTX负载开头的两字节原序号，再恢复主载荷类型
            packet.ssrc = int(group.items[0])
            packet.sequence_number = struct.unpack_from("!H", packet.payload)[0]
            packet.payload = packet.payload[2:]
            packet.payload_type = codec.parameters["apt"]
        # FlexFEC包只进入纠错缓存，恢复出的主包才送给接收器
        if context.flex and packet.payload_type == context.flex.payloadType:
            context.stats["fec_received"] += 1
            restored = context.cache.add_fec(packet.payload, flex=True)
            for raw in restored:
                await self._recovered(context, raw, arrival)
            return
        # RED可能封装ULPFEC校验数据，也可能封装主音频和历史冗余块
        if context.red and packet.payload_type == context.red.payloadType:
            context.stats["red_received"] += 1
            pt, payload, blocks = red_unpack(packet.payload)
            if context.ulp and pt == context.ulp.payloadType:
                context.stats["fec_received"] += 1
                restored = context.cache.add_fec(payload, ssrc=packet.ssrc)
                for raw in restored:
                    await self._recovered(context, raw, arrival)
                # 带内校验占用了序号，交付空载荷让接收逻辑知道该序号没有真实视频数据
                packet.payload_type, packet.payload = context.primary.payloadType, b""
                await self._deliver(context, packet, arrival, False)
                return
            # 遍历冗余块，根据编解码器计算每块包含多少个采样时钟单位
            for block_pt, delta, block in blocks:
                codec = context.codecs.get(block_pt)
                if codec is None:
                    continue
                if codec.mimeType.lower() == "audio/opus":
                    duration = opus_library().opus_packet_get_nb_samples(block, len(block), 48000)
                elif codec.mimeType == "audio/PCMA":
                    duration = len(block)
                else:
                    continue
                if duration <= 0 or delta % duration or delta // duration > 48:
                    continue
                # 使用主包时间戳减去冗余块的偏移，已交付的音频时间戳无需重复恢复
                timestamp = (packet.timestamp - delta) & 0xFFFFFFFF
                if (packet.ssrc, timestamp) in context.audio_timestamps:
                    continue
                # RED 会省略原始序号；需要在有填充时校验推断结果
                if context.last_audio is None or context.last_audio[0] != packet.ssrc:
                    continue
                _, last_seq, last_timestamp = context.last_audio
                # RED 不提供原始序号，结合最近主包、时间差和填充包历史推算，无法确定时放弃
                sequence = red_sequence(
                    packet.sequence_number,
                    packet.timestamp,
                    delta,
                    duration,
                    last_seq,
                    last_timestamp,
                    {seq for ssrc, seq in context.padding if ssrc == packet.ssrc},
                )
                if sequence is None:
                    continue
                # 将主包复制并改写为历史冗余包的载荷、序号与时间戳，避免改坏当前主包
                recovered = copy.deepcopy(packet)
                recovered.payload_type, recovered.payload = block_pt, block
                recovered.sequence_number = sequence
                recovered.timestamp = timestamp
                if (packet.ssrc, recovered.sequence_number) not in context.delivered:
                    context.stats["red_recovered"] += 1
                    self.emit(
                        "red.recovered",
                        mid=context.transceiver.mid,
                        ssrc=recovered.ssrc,
                        sequence=recovered.sequence_number,
                        payload_sha256=hashlib.sha256(recovered.payload).hexdigest(),
                    )
                    await self._deliver(context, recovered, arrival, True)
            packet.payload_type, packet.payload = pt, payload
        # 视频主媒体先缓存到纠错方程中，新到原包也可能触发其他丢包恢复
        if context.transceiver.kind == "video" and packet.payload_type == context.primary.payloadType:
            context.cache.add_media(
                packet.ssrc, packet.sequence_number, context.packet_bytes(packet, zero=True)
            )
            for raw in context.cache.recover():
                await self._recovered(context, raw, arrival)
        await self._deliver(context, packet, arrival, False)

    # 将恢复的 RTP 重新解析并交付，同时记录恢复统计与诊断
    async def _recovered(self, context, raw, arrival):
        packet = RtpPacket.parse(raw, context.map)
        # 恢复包没有真实线路到达时对应的TWCC编号和发送时刻，所以清除这些扩展
        packet.extensions.transport_sequence_number = None
        packet.extensions.abs_send_time = None
        if (packet.ssrc, packet.sequence_number) not in context.delivered:
            context.stats["fec_recovered"] += 1
            self.emit(
                "fec.recovered",
                mid=context.transceiver.mid,
                sequence=packet.sequence_number,
                fec="flexfec-03" if context.flex else "ulpfec",
            )
            await self._deliver(context, packet, arrival, True)

    # 去重后把主媒体交给原接收器，并衔接恢复标记、缓冲及网络统计
    async def _deliver(self, context, packet, arrival, recovered):
        # 以媒体源标识和序号组成的二元组作为去重键，重复的重传或纠错结果只交付一次
        key = (packet.ssrc, packet.sequence_number)
        if key in context.delivered:
            return
        context.delivered[key] = True
        while len(context.delivered) > 512:
            context.delivered.popitem(last=False)
        # 音频记录时间戳与序号的对应关系，供后续RED推断使用
        if context.transceiver.kind == "audio" and packet.payload:
            context.audio_timestamps[(packet.ssrc, packet.timestamp)] = packet.sequence_number
            while len(context.audio_timestamps) > 128:
                context.audio_timestamps.popitem(last=False)
            if not recovered:
                context.last_audio = (packet.ssrc, packet.sequence_number, packet.timestamp)
        packet._repair_delivered = True
        # 修复后的数据可解码，但不能冒充网络收到的原包改变原始丢包统计
        stats = context.receiver._RTCRtpReceiver__remote_streams.get(packet.ssrc)
        had_add = stats is not None and "add" in stats.__dict__
        old_add = getattr(stats, "add", None)
        if recovered and stats:
            stats.add = lambda packet: None
        # try-finally 确保无论接收处理成功或异常，都恢复原统计方法
        try:
            await context.receiver._handle_rtp_packet(packet, arrival_time_ms=arrival)
        finally:
            if recovered and stats:
                if had_add:
                    stats.add = old_add
                else:
                    del stats.add

    # 周期生成传输级反馈，连接关闭时由所属扩展对象取消任务
    async def _feedback_loop(self, transport, contexts, wire):
        state = self.states[transport]
        # 后台协程每0.1秒检查连接是否就绪，并发送当前有必要反馈的到达窗口
        while True:
            await asyncio.sleep(0.1)
            if transport.state != "connected":
                continue
            report = state.report(contexts[0].sender._ssrc)
            if report:
                try:
                    await wire(report)
                    self.emit("twcc.feedback.sent", bytes=len(report))
                except ConnectionError:
                    return
