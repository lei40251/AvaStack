# 根据 Offer 为每条连接协商 RED/FEC 与 transport-cc 扩展
# 原生 aiortc 编解码器只看到主编码，线路包装层负责修复包、RTX、重复过滤和网络统计衔接
"""Per-connection RED/FEC and transport-wide feedback, negotiated from the Offer"""

import asyncio
import copy
import hashlib
import secrets
import struct
from collections import OrderedDict
from dataclasses import dataclass

from aiortc import RTCSessionDescription, clock
from aiortc.rtcrtpparameters import RTCRtcpFeedback, RTCRtpParameters
from aiortc.rtcrtpreceiver import StreamStatistics
from aiortc.rtp import HeaderExtensionsMap, RtcpPacket, RtpPacket, is_rtcp, wrap_rtx
from aiortc.sdp import GroupDescription, SessionDescription, SsrcDescription

from .opus_receive import opus_library
from .repair_packetizer import reserve_repair_space
from .rtp_repair import FecCache, fec_pack, red_pack, red_sequence, red_unpack
from .twcc import TwccState, rtcp_parts
from .video_send import VideoSendPolicy

TWCC = "http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01"
AUX = {"audio/red", "video/red", "video/ulpfec", "video/flexfec-03"}


# 连接级修复选项；实际启用能力还受 Offer 中的编码与扩展支持约束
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
            raise ValueError("RTP repair options invalid")
        result = cls(**value)
        if result.video_fec not in ("auto", "off", "ulpfec", "flexfec"):
            raise ValueError("Unknown video FEC mode")
        if type(result.audio_red) is not bool or type(result.twcc) is not bool:
            raise ValueError("RED/TWCC flags must be boolean")
        return result


# 单条媒体的协商结果、修复 SSRC、线路历史和恢复缓存
class MediaContext:
    def __init__(self, transceiver, remote, options, emit):
        self.transceiver, self.remote, self.emit = transceiver, remote, emit
        self.sender, self.receiver = transceiver.sender, transceiver.receiver
        self.primary = transceiver._codecs[0]
        self.red = self.ulp = self.flex = None
        peer = {c.mimeType: c for c in remote.rtp.codecs}
        if transceiver.kind == "audio" and options.audio_red:
            red = peer.get("audio/red")
            if (
                red
                and red.clockRate == self.primary.clockRate
                and any(str(self.primary.payloadType) in key.split("/") for key in red.parameters)
            ):
                self.red = copy.deepcopy(red)
        if transceiver.kind == "video":
            mode = options.video_fec
            if mode in ("auto", "flexfec") and "video/flexfec-03" in peer:
                self.flex = copy.deepcopy(peer["video/flexfec-03"])
            elif mode in ("auto", "ulpfec") and "video/red" in peer and "video/ulpfec" in peer:
                self.red = copy.deepcopy(peer["video/red"])
                self.ulp = copy.deepcopy(peer["video/ulpfec"])
        auxiliaries = [c for c in (self.red, self.ulp, self.flex) if c]
        transceiver._codecs = copy.deepcopy(transceiver._codecs)
        # RED is selected on the wire, while the native encoder still receives Opus
        if transceiver.kind == "audio" and self.red:
            transceiver._codecs.insert(0, self.red)
        else:
            transceiver._codecs += auxiliaries
        for c in remote.rtp.codecs:
            if c.mimeType == "video/rtx" and self.red and c.parameters.get("apt") == self.red.payloadType:
                transceiver._codecs.append(copy.deepcopy(c))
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
        self.map = HeaderExtensionsMap()
        self.map.configure(RTCRtpParameters(headerExtensions=transceiver._headerExtensions))
        self.twcc = any(e.uri == TWCC for e in transceiver._headerExtensions)
        self.codecs = {c.payloadType: c for c in transceiver._codecs}
        self.fec_ssrc = secrets.randbits(32) or 1
        while self.fec_ssrc in (self.sender._ssrc, self.sender._rtx_ssrc):
            self.fec_ssrc = secrets.randbits(32)
        self.sender._repair_ssrc = self.fec_ssrc
        self.fec_sequence = secrets.randbelow(32768)
        self.offset = 0
        self.peer_loss = 0.0
        self.group = []
        self.previous_audio = None
        self.history = OrderedDict()
        self.cache = FecCache()
        self.delivered = OrderedDict()
        self.padding = OrderedDict()
        self.audio_timestamps = OrderedDict()
        self.last_audio = None
        self.stats = dict(
            red_sent=0, red_received=0, red_recovered=0, fec_sent=0, fec_received=0, fec_recovered=0
        )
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
        if self.flex or self.ulp:
            reserve_repair_space(self.sender, self.primary.mimeType)
        self.video = None
        if transceiver.kind == "video":
            self.video = VideoSendPolicy(options.video_fec == "auto", self.sender._send_keyframe)
            original_frame = self.sender._next_encoded_frame
            last_bitrate = None

            async def encoded(parameters):
                nonlocal last_bitrate
                if self.sender.track is not None and self.video.skip_frame():
                    await self.sender.track.recv()
                    return None
                frame = await original_frame(parameters)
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

            self.sender._next_encoded_frame = encoded
        # 必须在原生 send/receive 看到协商参数之前剔除辅助编码，封装仍在线路层完成
        self._native_parameters()

    # 过滤扩展辅助编码，让原生编解码器只处理实际媒体编码参数
    def _native_parameters(self):
        self.sender.send = self._filter_codecs(self.sender.send)
        self.receiver.receive = self._filter_codecs(self.receiver.receive)

    def _filter_codecs(self, original):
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
        self.emit = diagnostics.event if diagnostics else (lambda *a, **k: None)
        remote = {m.rtp.muxId: m for m in SessionDescription.parse(offer).media}
        self.contexts = [
            MediaContext(transceiver, remote[transceiver.mid], options, self.emit)
            for transceiver in pc.getTransceivers()
            if transceiver.mid in remote
        ]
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
        async def close():
            if self.closed:
                return await original_close()
            self.closed = True
            for task in self.tasks:
                task.cancel()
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
        original_rtp = transport._handle_rtp_data
        original_rtcp = transport._handle_rtcp_data

        async def rtp(data, arrival_time_ms):
            try:
                await self.receive_rtp(transport, contexts, data, arrival_time_ms, original_rtp)
            except (ValueError, IndexError, struct.error) as error:
                self.emit("repair.packet.error", detail=str(error))

        async def rtcp(data):
            other = []
            try:
                for raw in rtcp_parts(data):
                    if raw[1] == 205 and raw[0] & 31 == 15 and transport in self.states:
                        state = self.states[transport]
                        samples = state.loss_samples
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
            self.tasks.append(asyncio.create_task(self._feedback_loop(transport, contexts, wire)))

    def _install_retransmission(self, transport, context, wire):
        async def retransmit(sequence):
            raw = context.history.get(sequence)
            if context.video and not context.video.allow_retry(
                sequence, len(raw) + 2 if raw else 0, context.sender._RTCRtpSender__rtt
            ):
                return
            if raw is None:
                return
            packet = RtpPacket.parse(raw, context.map)
            # Match RTX apt to primary media; keep RED for repair packets
            if context.red and packet.payload_type == context.red.payloadType:
                pt, payload, _ = red_unpack(packet.payload)
                if pt == context.primary.payloadType:
                    packet.payload_type, packet.payload = pt, payload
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
        if context.twcc and transport in self.states:
            packet.extensions.transport_sequence_number = self.states[transport].sent_packet(
                len(packet.payload) + 32, primary_video=False
            )
        await wire(packet.serialize(context.map))

    # 包装 RED 并记录线路包，在完整视频帧边界生成适量 FEC 修复包
    async def send_rtp(self, transport, context, packet, wire):
        if packet.ssrc != context.sender._ssrc or packet.payload_type != context.primary.payloadType:
            return await self._wire(transport, context, packet, wire)
        packet.sequence_number = (packet.sequence_number + context.offset) & 65535
        if context.video:
            await context.video.pace(len(packet.payload) + 32)
            if packet.extensions.abs_send_time is not None:
                packet.extensions.abs_send_time = (clock.current_ntp_time() >> 14) & 0xFFFFFF
        if context.twcc:
            packet.extensions.transport_sequence_number = self.states[transport].sent_packet(
                len(packet.payload) + 32, primary_video=bool(context.video)
            )
        parity = 0
        if context.flex or context.ulp:
            loss = max(context.peer_loss, self.states[transport].last_loss if transport in self.states else 0)
            parity = context.video.parity_rows(loss)
            if not parity:
                context.group.clear()
        source = context.packet_bytes(packet, zero=True) if parity else None
        original_length = len(packet.payload)
        if context.red:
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
            # In-band ULPFEC must follow a complete frame, never split its media packets
            # 只在视频帧结束 marker 之后插入带内修复包，避免同一帧被额外序号切断
            if len(context.group) >= 4 and packet.marker:
                group = context.group
                context.group = []
                # Interleaving gives two-packet bursts independent parity equations
                rows = []
                for start in range(0, len(group), 4):
                    window = group[start : start + 4]
                    rows.extend([window[::2], window[1::2]] if parity == 2 and len(window) > 1 else [window])
                for i, row in enumerate(rows):
                    repair = fec_pack(row, flex=bool(context.flex))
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
                        context.offset += 1
                    await context.video.pace(len(fec.payload) + 32)
                    context.stats["fec_sent"] += 1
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
        if not packet.payload:
            # Chrome bandwidth probes may use RED's PT with RTP padding and no RED header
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
            buffer = getattr(context.receiver, "_audio_recovery_buffer", None)
            if context.transceiver.kind == "audio" and buffer is not None:
                frame = buffer.skip_sequence(packet.ssrc, packet.sequence_number)
                if frame is not None:
                    frame.timestamp = context.receiver._RTCRtpReceiver__timestamp_mapper.map(frame.timestamp)
                    codec = context.receiver._RTCRtpReceiver__codecs[frame.payload_type]
                    context.receiver._RTCRtpReceiver__decoder_queue.put((codec, frame))
            return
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
            packet.ssrc = int(group.items[0])
            packet.sequence_number = struct.unpack_from("!H", packet.payload)[0]
            packet.payload = packet.payload[2:]
            packet.payload_type = codec.parameters["apt"]
        if context.flex and packet.payload_type == context.flex.payloadType:
            context.stats["fec_received"] += 1
            restored = context.cache.add_fec(packet.payload, flex=True)
            for raw in restored:
                await self._recovered(context, raw, arrival)
            return
        if context.red and packet.payload_type == context.red.payloadType:
            context.stats["red_received"] += 1
            pt, payload, blocks = red_unpack(packet.payload)
            if context.ulp and pt == context.ulp.payloadType:
                context.stats["fec_received"] += 1
                restored = context.cache.add_fec(payload, ssrc=packet.ssrc)
                for raw in restored:
                    await self._recovered(context, raw, arrival)
                # The in-band repair sequence number is padding, not missing video data
                packet.payload_type, packet.payload = context.primary.payloadType, b""
                await self._deliver(context, packet, arrival, False)
                return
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
                timestamp = (packet.timestamp - delta) & 0xFFFFFFFF
                if (packet.ssrc, timestamp) in context.audio_timestamps:
                    continue
                # RED omits original sequence numbers; validate inference across padding
                if context.last_audio is None or context.last_audio[0] != packet.ssrc:
                    continue
                _, last_seq, last_timestamp = context.last_audio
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
        key = (packet.ssrc, packet.sequence_number)
        if key in context.delivered:
            return
        context.delivered[key] = True
        while len(context.delivered) > 512:
            context.delivered.popitem(last=False)
        if context.transceiver.kind == "audio" and packet.payload:
            context.audio_timestamps[(packet.ssrc, packet.timestamp)] = packet.sequence_number
            while len(context.audio_timestamps) > 128:
                context.audio_timestamps.popitem(last=False)
            if not recovered:
                context.last_audio = (packet.ssrc, packet.sequence_number, packet.timestamp)
        packet._repair_delivered = True
        stats = context.receiver._RTCRtpReceiver__remote_streams.get(packet.ssrc)
        had_add = stats is not None and "add" in stats.__dict__
        old_add = getattr(stats, "add", None)
        if recovered and stats:
            stats.add = lambda packet: None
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
