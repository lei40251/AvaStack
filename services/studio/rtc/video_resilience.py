# 按对端能力协商并观察视频 NACK、PLI、FIR 和 REMB 反馈
# 对 media_ssrc 为零的 FIR 按 FCI 中的目标 SSRC 路由，并过滤相同 FIR 序号的重复处理
"""Negotiate and observe implemented VP8/H264 feedback"""
import copy
import struct

from aiortc.rtcrtpparameters import RTCRtcpFeedback
from aiortc.rtp import RtcpPacket, RtcpPsfbPacket, RtcpRtpfbPacket, unpack_remb_fci
from aiortc.sdp import SessionDescription


# 按 Offer 中对应媒体的能力添加 FIR，并安装反馈观察与必要路由
def configure_video_resilience(pc, offer_sdp, diagnostics=None):
    emit = diagnostics.event if diagnostics else (lambda *args, **kwargs: None)
    offered = {m.rtp.muxId:m for m in SessionDescription.parse(offer_sdp).media if m.kind=="video"}
    routes = {}
    for t in pc.getTransceivers():
        if t.kind != "video" or t.mid not in offered:
            continue
        remote = {c.payloadType:c for c in offered[t.mid].rtp.codecs}
        t._codecs = copy.deepcopy(t._codecs)
        fir = RTCRtcpFeedback(type="ccm", parameter="fir")
        for c in t._codecs:
            peer = remote.get(c.payloadType)
            if c.mimeType in ("video/VP8","video/H264") and peer and fir in peer.rtcpFeedback:
                if fir not in c.rtcpFeedback:
                    c.rtcpFeedback.append(fir)
        _observe(t.sender, emit)
        if fir in t._codecs[0].rtcpFeedback:
            routes.setdefault(t.sender.transport,[]).append(t.sender)
    for transport, senders in routes.items():
        _route_fir(transport, senders)


# 调用原始反馈处理后记录 NACK/PLI/FIR/REMB 与编码器实际目标码率
def _observe(sender, emit):
    original = sender._handle_rtcp_packet
    async def handle(packet):
        name, fields = None, {"ssrc":sender._ssrc}
        if isinstance(packet,RtcpRtpfbPacket) and packet.fmt==1:
            name, fields["lost"] = "nack", packet.lost
        elif isinstance(packet,RtcpPsfbPacket):
            name = {1:"pli",4:"fir",15:"remb"}.get(packet.fmt)
            if name=="remb":
                try:
                    fields["estimated_bitrate"],_ = unpack_remb_fci(packet.fci)
                except ValueError:
                    name = None
        await original(packet)
        if name:
            encoder = sender._RTCRtpSender__encoder
            emit("video.feedback",feedback=name,target_bitrate=getattr(encoder,"target_bitrate",None),**fields)
    sender._handle_rtcp_packet = handle


# 从 FIR 的 FCI 中寻找目标发送器，对相同来源和请求序号去重后转交处理
def _route_fir(transport, senders):
    original, last = transport._handle_rtcp_data, {}
    async def handle(data):
        await original(data)
        try:
            packets = RtcpPacket.parse(data)
        except ValueError:
            return
        for p in packets:
            if not isinstance(p,RtcpPsfbPacket) or p.fmt!=4 or p.media_ssrc!=0 or not p.fci or len(p.fci)%8:
                continue
            for offset in range(0,len(p.fci),8):
                target,sequence = struct.unpack_from("!IB",p.fci,offset)
                for sender in senders:
                    if sender._ssrc!=target:
                        continue
                    key = (p.ssrc,target)
                    if last.get(key)==sequence:
                        continue
                    if len(last)>=32:
                        last.clear()
                    last[key]=sequence
                    await sender._handle_rtcp_packet(p)
    transport._handle_rtcp_data = handle
