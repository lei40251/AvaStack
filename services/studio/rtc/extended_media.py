# 根据 Offer 为每条连接协商 RED/FEC 与 transport-cc 扩展
# 原生 aiortc 编解码器只看到主编码，线路包装层负责修复包、RTX、重复过滤和网络统计衔接
"""Per-connection RED/FEC and transport-wide feedback, negotiated from the Offer"""
import asyncio
import copy
import secrets
import hashlib
import struct
import time
from collections import OrderedDict
from dataclasses import dataclass

from aiortc import RTCSessionDescription, clock
from aiortc.rtp import HeaderExtensionsMap, RtpPacket, RtcpPacket, is_rtcp, wrap_rtx
from aiortc.rtcrtpparameters import RTCRtcpFeedback, RTCRtpParameters
from aiortc.sdp import SessionDescription, GroupDescription, SsrcDescription
from .rtp_repair import red_pack, red_unpack, red_sequence, fec_pack, FecCache
from .twcc import TwccState, rtcp_parts
from .opus_receive import opus_library
from .repair_packetizer import reserve_repair_space
from .video_send import VideoSendPolicy
from aiortc.rtcrtpreceiver import StreamStatistics

TWCC="http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01"
AUX={"audio/red","video/red","video/ulpfec","video/flexfec-03"}


# 连接级修复选项；实际启用能力还受 Offer 中的编码与扩展支持约束
@dataclass(frozen=True)
class RepairOptions:
    video_fec: str="auto"
    audio_red: bool=True
    twcc: bool=True

    # 解析外部参数并限制允许字段、类型及取值，缺省输入返回默认选项
    @classmethod
    def parse(cls,value):
        if value is None:return cls()
        if not isinstance(value,dict) or set(value)-{"video_fec","audio_red","twcc"}:
            raise ValueError("RTP repair options invalid")
        result=cls(**value)
        if result.video_fec not in ("auto","off","ulpfec","flexfec"):
            raise ValueError("Unknown video FEC mode")
        if type(result.audio_red) is not bool or type(result.twcc) is not bool:
            raise ValueError("RED/TWCC flags must be boolean")
        return result


# 单条媒体的协商结果、修复 SSRC、线路历史和恢复缓存
class Context:
    def __init__(self,t,remote,options,emit):
        self.t,self.remote,self.emit=t,remote,emit
        self.sender,self.receiver=t.sender,t.receiver
        self.primary=t._codecs[0]
        self.red=self.ulp=self.flex=None
        peer={c.mimeType:c for c in remote.rtp.codecs}
        if t.kind=="audio" and options.audio_red:
            red=peer.get("audio/red")
            if red and red.clockRate==self.primary.clockRate and any(
                    str(self.primary.payloadType) in key.split("/") for key in red.parameters):
                self.red=copy.deepcopy(red)
        if t.kind=="video":
            mode=options.video_fec
            if mode in ("auto","flexfec") and "video/flexfec-03" in peer:
                self.flex=copy.deepcopy(peer["video/flexfec-03"])
            elif mode in ("auto","ulpfec") and "video/red" in peer and "video/ulpfec" in peer:
                self.red=copy.deepcopy(peer["video/red"])
                self.ulp=copy.deepcopy(peer["video/ulpfec"])
        auxiliaries=[c for c in (self.red,self.ulp,self.flex) if c]
        t._codecs=copy.deepcopy(t._codecs)
        # RED is selected on the wire, while the native encoder still receives Opus
        if t.kind=="audio" and self.red:t._codecs.insert(0,self.red)
        else:t._codecs+=auxiliaries
        for c in remote.rtp.codecs:
            if c.mimeType=="video/rtx" and self.red and c.parameters.get("apt")==self.red.payloadType:
                t._codecs.append(copy.deepcopy(c))
        if options.twcc:
            extension=next((e for e in remote.rtp.headerExtensions if e.uri==TWCC),None)
            if extension and any(f.type=="transport-cc" for c in remote.rtp.codecs for f in c.rtcpFeedback):
                if not any(e.uri==TWCC for e in t._headerExtensions):t._headerExtensions.append(copy.deepcopy(extension))
                for c in t._codecs:
                    other=next((r for r in remote.rtp.codecs if r.payloadType==c.payloadType),None)
                    feedback=RTCRtcpFeedback(type="transport-cc")
                    if other and feedback in other.rtcpFeedback and feedback not in c.rtcpFeedback:
                        c.rtcpFeedback.append(feedback)
        self.map=HeaderExtensionsMap()
        self.map.configure(RTCRtpParameters(headerExtensions=t._headerExtensions))
        self.twcc=any(e.uri==TWCC for e in t._headerExtensions)
        self.codecs={c.payloadType:c for c in t._codecs}
        self.fec_ssrc=secrets.randbits(32) or 1
        while self.fec_ssrc in (self.sender._ssrc,self.sender._rtx_ssrc):self.fec_ssrc=secrets.randbits(32)
        self.sender._repair_ssrc=self.fec_ssrc
        self.fec_sequence=secrets.randbelow(32768)
        self.offset=0
        self.peer_loss=0.0
        self.group=[]
        self.previous_audio=None
        self.history=OrderedDict()
        self.cache=FecCache()
        self.delivered=OrderedDict()
        self.padding=OrderedDict()
        self.audio_timestamps=OrderedDict()
        self.last_audio=None
        self.stats=dict(red_sent=0,red_received=0,red_recovered=0,fec_sent=0,fec_received=0,fec_recovered=0)
        self.wire_rtx=next((c.payloadType for c in t._codecs if c.mimeType=="video/rtx"
                           and c.parameters.get("apt")== (self.red.payloadType if self.red else self.primary.payloadType)),None)
        emit("repair.negotiated",mid=t.mid,codec=self.primary.mimeType,
             red_pt=self.red.payloadType if self.red else None,
             ulpfec_pt=self.ulp.payloadType if self.ulp else None,
             flexfec_pt=self.flex.payloadType if self.flex else None,twcc=self.twcc)
        if self.flex or self.ulp:reserve_repair_space(self.sender,self.primary.mimeType)
        self.video = None
        if t.kind=="video":
            self.video = VideoSendPolicy(options.video_fec == "auto", self.sender._send_keyframe)
            original_frame=self.sender._next_encoded_frame
            last_bitrate=None
            async def encoded(parameters):
                nonlocal last_bitrate
                if self.sender.track is not None and self.video.skip_frame():
                    await self.sender.track.recv()
                    return None
                frame=await original_frame(parameters)
                encoder=self.sender._RTCRtpSender__encoder
                if frame is not None:
                    self.video.start_frame(frame.payloads, getattr(encoder, "target_bitrate", None))
                codec=getattr(encoder,"codec",None)
                bitrate=getattr(codec,"bit_rate",None)
                if bitrate is not None and bitrate!=last_bitrate:
                    self.emit("video.encoder.bitrate",mid=t.mid,codec=self.primary.mimeType,
                              encoded_bitrate=bitrate,target_bitrate=getattr(encoder,"target_bitrate",None))
                    last_bitrate=bitrate
                return frame
            self.sender._next_encoded_frame=encoded
        # 必须在原生 send/receive 看到协商参数之前剔除辅助编码，封装仍在线路层完成
        self._native_parameters()

    # 过滤扩展辅助编码，让原生编解码器只处理实际媒体编码参数
    def _native_parameters(self):
        for owner,name in ((self.sender,"send"),(self.receiver,"receive")):
            original=getattr(owner,name)
            # 在项目根目录执行命令，非零退出码交由调用方统一处理
            async def run(parameters,original=original):
                parameters=copy.copy(parameters)
                parameters.codecs=[c for c in parameters.codecs if c.mimeType not in AUX
                                  and not (c.mimeType=="video/rtx" and self.red and c.parameters.get("apt")==self.red.payloadType)]
                return await original(parameters)
            setattr(owner,name,run)

    # 按协商扩展序列化 RTP；校验计算时可将易变发送时间和传输序号归零
    def packet_bytes(self,p,zero=False):
        if zero:
            p=copy.deepcopy(p)
            for key in ("abs_send_time","transport_sequence_number","transmission_offset"):
                if getattr(p.extensions,key) is not None:setattr(p.extensions,key,0)
        return p.serialize(self.map)


# 按共享 transport 汇总媒体上下文，并管理收发包装及反馈任务生命周期
class ExtendedMedia:
    def __init__(self,pc,offer,options,diagnostics=None):
        self.pc=pc
        self.emit=diagnostics.event if diagnostics else (lambda *a,**k:None)
        remote={m.rtp.muxId:m for m in SessionDescription.parse(offer).media}
        self.contexts=[Context(t,remote[t.mid],options,self.emit) for t in pc.getTransceivers() if t.mid in remote]
        self.by_transport={}
        for ctx in self.contexts:self.by_transport.setdefault(ctx.sender.transport,[]).append(ctx)
        self.states={transport:TwccState(self.emit) for transport,contexts in self.by_transport.items() if any(c.twcc for c in contexts)}
        self.tasks=[]
        self.closed=False
        original_close=pc.close
        # 取消并等待反馈任务，关闭原连接后输出各媒体的修复统计
        async def close():
            if self.closed:return await original_close()
            self.closed=True
            for task in self.tasks:task.cancel()
            await asyncio.gather(*self.tasks,return_exceptions=True)
            try:await original_close()
            finally:
                for ctx in self.contexts:
                    self.emit("repair.summary",mid=ctx.t.mid,**ctx.stats)
                    if ctx.video:
                        self.emit("video.send.summary", mid=ctx.t.mid, **ctx.video.stats)
        pc.close=close

    # 在 SDP Answer 中补充 FlexFEC 的独立 SSRC 和 FEC-FR 关联
    def answer(self,description):
        parsed=SessionDescription.parse(description.sdp)
        for ctx in self.contexts:
            if not ctx.flex:continue
            media=next(m for m in parsed.media if m.rtp.muxId==ctx.t.mid)
            cname=media.ssrc[0].cname
            media.ssrc.append(SsrcDescription(ssrc=ctx.fec_ssrc,cname=cname))
            media.ssrc_group.append(GroupDescription(semantic="FEC-FR",items=[ctx.sender._ssrc,ctx.fec_ssrc]))
        return RTCSessionDescription(sdp=str(parsed),type=description.type)

    # 按 transport 安装 RTP 修复与 TWCC 接收包装，其他 RTCP 继续交给原处理器
    def install_receive(self):
        for transport,contexts in self.by_transport.items():
            original_rtp=transport._handle_rtp_data
            original_rtcp=transport._handle_rtcp_data
            async def rtp(data,arrival_time_ms,transport=transport,contexts=contexts,original=original_rtp):
                try:
                    await self.receive_rtp(transport,contexts,data,arrival_time_ms,original)
                except (ValueError,IndexError,struct.error) as error:
                    self.emit("repair.packet.error",detail=str(error))
            async def rtcp(data,transport=transport,contexts=contexts,original=original_rtcp):
                other=[]
                try:
                    for raw in rtcp_parts(data):
                        if raw[1]==205 and raw[0]&31==15 and transport in self.states:
                            state = self.states[transport]
                            samples = state.loss_samples
                            state.consume(raw,[c.sender for c in contexts if c.video and c.twcc])
                            if state.loss_samples != samples:
                                for ctx in contexts:
                                    if ctx.video and ctx.twcc:
                                        ctx.video.feedback(state.last_loss)
                                        ctx.video.budget, ctx.video.budget_until = state.video_budget, state.budget_until
                        else:
                            if raw[1] in (200,201):
                                for report in RtcpPacket.parse(raw):
                                    for item in getattr(report,"reports",[]):
                                        for ctx in contexts:
                                            if item.ssrc==ctx.sender._ssrc:
                                                ctx.peer_loss=item.fraction_lost/256
                                                if ctx.video:
                                                    ctx.video.feedback(ctx.peer_loss)
                            other.append(raw)
                except (ValueError,IndexError,struct.error) as error:
                    self.emit("twcc.packet.error",detail=str(error))
                    return
                if other:await original(b"".join(other))
            transport._handle_rtp_data=rtp
            transport._handle_rtcp_data=rtcp

    # 安装媒体封装、线路历史重传与周期反馈任务，保持修复层的调用顺序
    def install_send(self):
        for transport,contexts in self.by_transport.items():
            wire=transport._send_rtp
            async def send(data,transport=transport,contexts=contexts,wire=wire):
                if is_rtcp(data):return await wire(data)
                p=RtpPacket.parse(data,transport._rtp_header_extensions_map)
                ctx=next((c for c in contexts if p.ssrc in (c.sender._ssrc,c.sender._rtx_ssrc)),None)
                if ctx is None:return await wire(data)
                await self.send_rtp(transport,ctx,p,wire)
            transport._send_rtp=send
            for ctx in contexts:
                if not (ctx.video or ctx.red):continue
                async def retransmit(sequence,ctx=ctx,transport=transport):
                    raw=ctx.history.get(sequence)
                    if ctx.video and not ctx.video.allow_retry(
                            sequence, len(raw) + 2 if raw else 0, ctx.sender._RTCRtpSender__rtt):
                        return
                    if raw is None:return
                    packet=RtpPacket.parse(raw,ctx.map)
                    # Match RTX apt to primary media; keep RED for repair packets
                    if ctx.red and packet.payload_type==ctx.red.payloadType:
                        pt,payload,_=red_unpack(packet.payload)
                        if pt==ctx.primary.payloadType:
                            packet.payload_type,packet.payload=pt,payload
                    rtx_pt=next((c.payloadType for c in ctx.t._codecs if c.mimeType=="video/rtx"
                                and c.parameters.get("apt")==packet.payload_type),None)
                    if rtx_pt is not None:
                        packet=wrap_rtx(packet,payload_type=rtx_pt,
                            sequence_number=ctx.sender._RTCRtpSender__rtx_sequence_number,ssrc=ctx.sender._rtx_ssrc)
                        ctx.sender._RTCRtpSender__rtx_sequence_number=(packet.sequence_number+1)&65535
                    # 直接重发线路历史，刷新传输级序号和发送时间，不重复生成冗余。
                    wire=self.wires[transport]
                    await self._wire(transport,ctx,packet,wire)
                ctx.sender._retransmit=retransmit
            self.wires=getattr(self,"wires",{})
            self.wires[transport]=wire
            if transport in self.states:
                self.tasks.append(asyncio.create_task(self._feedback_loop(transport,contexts,wire)))

    # 发送前刷新传输级序号，再按本媒体扩展映射序列化到原发送函数
    async def _wire(self,transport,ctx,p,wire):
        if ctx.video and p.extensions.abs_send_time is not None:
            p.extensions.abs_send_time = (clock.current_ntp_time() >> 14) & 0xFFFFFF
        if ctx.twcc and transport in self.states:
            p.extensions.transport_sequence_number=self.states[transport].sent_packet(len(p.payload)+32, primary_video=False)
        await wire(p.serialize(ctx.map))

    # 包装 RED 并记录线路包，在完整视频帧边界生成适量 FEC 修复包
    async def send_rtp(self,transport,ctx,p,wire):
        if p.ssrc!=ctx.sender._ssrc or p.payload_type!=ctx.primary.payloadType:
            return await self._wire(transport,ctx,p,wire)
        p.sequence_number=(p.sequence_number+ctx.offset)&65535
        if ctx.video:
            await ctx.video.pace(len(p.payload) + 32)
            if p.extensions.abs_send_time is not None:
                p.extensions.abs_send_time = (clock.current_ntp_time() >> 14) & 0xFFFFFF
        if ctx.twcc:
            p.extensions.transport_sequence_number=self.states[transport].sent_packet(len(p.payload)+32, primary_video=bool(ctx.video))
        parity = 0
        if ctx.flex or ctx.ulp:
            loss = max(ctx.peer_loss, self.states[transport].last_loss if transport in self.states else 0)
            parity = ctx.video.parity_rows(loss)
            if not parity:
                ctx.group.clear()
        source=ctx.packet_bytes(p,zero=True) if parity else None
        original_length=len(p.payload)
        if ctx.red:
            previous=[]
            if ctx.t.kind=="audio" and ctx.previous_audio:
                timestamp,pt,payload=ctx.previous_audio
                previous=[(pt,(p.timestamp-timestamp)&0xffffffff,payload)]
            original=p.payload
            p.payload=red_pack(p.payload_type,p.payload,previous)
            p.payload_type=ctx.red.payloadType
            if ctx.t.kind=="audio":ctx.previous_audio=(p.timestamp,ctx.primary.payloadType,original)
            ctx.stats["red_sent"]+=1
        raw=p.serialize(ctx.map)
        ctx.history[p.sequence_number]=raw
        if ctx.video:
            ctx.video.remember(p.sequence_number)
        while len(ctx.history)>VideoSendPolicy.HISTORY:ctx.history.popitem(last=False)
        await wire(raw)
        ctx.sender._RTCRtpSender__octet_count+=len(p.payload)-original_length
        if parity:
            ctx.group.append(source)
            ctx.group=ctx.group[-32:]
            # In-band ULPFEC must follow a complete frame, never split its media packets
            # 只在视频帧结束 marker 之后插入带内修复包，避免同一帧被额外序号切断
            if len(ctx.group)>=4 and p.marker:
                group=ctx.group
                ctx.group=[]
                # Interleaving gives two-packet bursts independent parity equations
                rows=[]
                for start in range(0,len(group),4):
                    window=group[start:start+4]
                    rows.extend([window[::2],window[1::2]] if parity == 2 and len(window)>1 else [window])
                for i,row in enumerate(rows):
                    repair=fec_pack(row,flex=bool(ctx.flex))
                    fec=RtpPacket(payload_type=ctx.flex.payloadType if ctx.flex else ctx.red.payloadType,
                        sequence_number=ctx.fec_sequence if ctx.flex else (p.sequence_number+1+i)&65535,
                        timestamp=p.timestamp,ssrc=ctx.fec_ssrc if ctx.flex else p.ssrc,payload=repair)
                    fec.extensions.mid=p.extensions.mid
                    if ctx.flex:ctx.fec_sequence=(ctx.fec_sequence+1)&65535
                    else:
                        fec.payload=red_pack(ctx.ulp.payloadType,repair)
                        ctx.offset+=1
                    await ctx.video.pace(len(fec.payload) + 32)
                    ctx.stats["fec_sent"]+=1
                    if not ctx.flex:
                        ctx.history[fec.sequence_number]=fec.serialize(ctx.map)
                        ctx.video.remember(fec.sequence_number, media=False)
                        ctx.sender._RTCRtpSender__packet_count+=1
                        ctx.sender._RTCRtpSender__octet_count+=len(fec.payload)
                    while len(ctx.history)>VideoSendPolicy.HISTORY:ctx.history.popitem(last=False)
                    await self._wire(transport,ctx,fec,wire)

    # 定位媒体上下文，识别填充、RTX、RED 与 FEC，将主媒体和恢复包交付接收器
    async def receive_rtp(self,transport,contexts,data,arrival,original):
        p=RtpPacket.parse(data,transport._rtp_header_extensions_map)
        candidates=[c for c in contexts if p.payload_type in c.codecs]
        ctx=next((c for c in candidates if any(item.ssrc==p.ssrc for item in c.remote.ssrc)),
                 next((c for c in candidates if p.extensions.mid==c.t.mid),candidates[0] if len(candidates)==1 else None))
        if ctx is None:return await original(data,arrival_time_ms=arrival)
        p=RtpPacket.parse(data,ctx.map)
        if not ctx.receiver._RTCRtpReceiver__started:return
        if not p.payload:
            # Chrome bandwidth probes may use RED's PT with RTP padding and no RED header
            if p.extensions.transport_sequence_number is not None and transport in self.states:
                self.states[transport].received(p.extensions.transport_sequence_number)
            ctx.padding[(p.ssrc,p.sequence_number)]=True
            while len(ctx.padding)>512:ctx.padding.popitem(last=False)
            ctx.delivered[(p.ssrc,p.sequence_number)]=True
            while len(ctx.delivered)>512:ctx.delivered.popitem(last=False)
            streams=ctx.receiver._RTCRtpReceiver__remote_streams
            if p.ssrc not in streams:streams[p.ssrc]=StreamStatistics(ctx.primary.clockRate)
            streams[p.ssrc].add(p)
            buffer=getattr(ctx.receiver,"_audio_recovery_buffer",None)
            if ctx.t.kind=="audio" and buffer is not None:
                frame=buffer.skip_sequence(p.ssrc,p.sequence_number)
                if frame is not None:
                    frame.timestamp=ctx.receiver._RTCRtpReceiver__timestamp_mapper.map(frame.timestamp)
                    codec=ctx.receiver._RTCRtpReceiver__codecs[frame.payload_type]
                    ctx.receiver._RTCRtpReceiver__decoder_queue.put((codec,frame))
            return
        if ctx.t.kind=="audio":
            drop=getattr(ctx.receiver,"_loss_before_repair",None)
            if drop:
                candidate=copy.deepcopy(p)
                if ctx.red and p.payload_type==ctx.red.payloadType:
                    pt,payload,_=red_unpack(p.payload)
                    candidate.payload_type,candidate.payload=pt,payload
                if drop(candidate):return
        if p.extensions.transport_sequence_number is not None and transport in self.states:
            self.states[transport].received(p.extensions.transport_sequence_number)
        codec=ctx.codecs.get(p.payload_type)
        if codec and codec.mimeType=="video/rtx":
            if len(p.payload)<2:return
            group=next((g for g in ctx.remote.ssrc_group if g.semantic=="FID" and len(g.items)==2 and int(g.items[1])==p.ssrc),None)
            if group is None:return
            p.ssrc=int(group.items[0])
            p.sequence_number=struct.unpack_from("!H",p.payload)[0]
            p.payload=p.payload[2:]
            p.payload_type=codec.parameters["apt"]
        if ctx.flex and p.payload_type==ctx.flex.payloadType:
            ctx.stats["fec_received"]+=1
            restored=ctx.cache.add_fec(p.payload,flex=True)
            for raw in restored:await self._recovered(ctx,raw,arrival)
            return
        if ctx.red and p.payload_type==ctx.red.payloadType:
            ctx.stats["red_received"]+=1
            pt,payload,blocks=red_unpack(p.payload)
            if ctx.ulp and pt==ctx.ulp.payloadType:
                ctx.stats["fec_received"]+=1
                restored=ctx.cache.add_fec(payload,ssrc=p.ssrc)
                for raw in restored:await self._recovered(ctx,raw,arrival)
                # The in-band repair sequence number is padding, not missing video data
                p.payload_type,p.payload=ctx.primary.payloadType,b""
                await self._deliver(ctx,p,arrival,False)
                return
            for block_pt,delta,block in blocks:
                codec=ctx.codecs.get(block_pt)
                if codec is None:continue
                if codec.mimeType.lower()=="audio/opus":
                    duration=opus_library().opus_packet_get_nb_samples(block,len(block),48000)
                elif codec.mimeType=="audio/PCMA":duration=len(block)
                else:continue
                if duration<=0 or delta%duration or delta//duration>48:continue
                timestamp=(p.timestamp-delta)&0xffffffff
                if (p.ssrc,timestamp) in ctx.audio_timestamps:continue
                # RED omits original sequence numbers; validate inference across padding
                if ctx.last_audio is None or ctx.last_audio[0]!=p.ssrc:continue
                _,last_seq,last_timestamp=ctx.last_audio
                sequence=red_sequence(p.sequence_number,p.timestamp,delta,duration,last_seq,last_timestamp,
                    {seq for ssrc,seq in ctx.padding if ssrc==p.ssrc})
                if sequence is None:continue
                recovered=copy.deepcopy(p)
                recovered.payload_type,recovered.payload=block_pt,block
                recovered.sequence_number=sequence
                recovered.timestamp=timestamp
                if (p.ssrc,recovered.sequence_number) not in ctx.delivered:
                    ctx.stats["red_recovered"]+=1
                    self.emit("red.recovered",mid=ctx.t.mid,ssrc=recovered.ssrc,sequence=recovered.sequence_number,
                              payload_sha256=hashlib.sha256(recovered.payload).hexdigest())
                    await self._deliver(ctx,recovered,arrival,True)
            p.payload_type,p.payload=pt,payload
        if ctx.t.kind=="video" and p.payload_type==ctx.primary.payloadType:
            ctx.cache.add_media(p.ssrc,p.sequence_number,ctx.packet_bytes(p,zero=True))
            for raw in ctx.cache.recover():await self._recovered(ctx,raw,arrival)
        await self._deliver(ctx,p,arrival,False)

    # 将恢复的 RTP 重新解析并交付，同时记录恢复统计与诊断
    async def _recovered(self,ctx,raw,arrival):
        p=RtpPacket.parse(raw,ctx.map)
        p.extensions.transport_sequence_number=None
        p.extensions.abs_send_time=None
        if (p.ssrc,p.sequence_number) not in ctx.delivered:
            ctx.stats["fec_recovered"]+=1
            self.emit("fec.recovered",mid=ctx.t.mid,sequence=p.sequence_number,
                      fec="flexfec-03" if ctx.flex else "ulpfec")
            await self._deliver(ctx,p,arrival,True)

    # 去重后把主媒体交给原接收器，并衔接恢复标记、缓冲及网络统计
    async def _deliver(self,ctx,p,arrival,recovered):
        key=(p.ssrc,p.sequence_number)
        if key in ctx.delivered:return
        ctx.delivered[key]=True
        while len(ctx.delivered)>512:ctx.delivered.popitem(last=False)
        if ctx.t.kind=="audio" and p.payload:
            ctx.audio_timestamps[(p.ssrc,p.timestamp)]=p.sequence_number
            while len(ctx.audio_timestamps)>128:ctx.audio_timestamps.popitem(last=False)
            if not recovered:ctx.last_audio=(p.ssrc,p.sequence_number,p.timestamp)
        p._repair_delivered=True
        stats=ctx.receiver._RTCRtpReceiver__remote_streams.get(p.ssrc)
        had_add=stats is not None and "add" in stats.__dict__
        old_add=getattr(stats,"add",None)
        if recovered and stats:stats.add=lambda packet:None
        try:await ctx.receiver._handle_rtp_packet(p,arrival_time_ms=arrival)
        finally:
            if recovered and stats:
                if had_add:stats.add=old_add
                else:del stats.add

    # 周期生成传输级反馈，连接关闭时由所属扩展对象取消任务
    async def _feedback_loop(self,transport,contexts,wire):
        state=self.states[transport]
        while True:
            await asyncio.sleep(0.1)
            if transport.state!="connected":continue
            report=state.report(contexts[0].sender._ssrc)
            if report:
                try:
                    await wire(report)
                    self.emit("twcc.feedback.sent",bytes=len(report))
                except ConnectionError:return
