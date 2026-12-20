# 按对端能力协商并观察视频 NACK、PLI、FIR 和 REMB 反馈
# 对 media_ssrc 为零的 FIR 按 FCI 中的目标 SSRC 路由，并过滤相同 FIR 序号的重复处理
"""协商并观察已实现的 VP8/H264 反馈机制

功能：协商并观察视频 NACK、PLI、FIR、REMB 反馈。
上游：api/webrtc.py。
下游：无项目内导入。
"""
import copy  # 标准库 copy：深浅拷贝
import struct  # 标准库 struct：二进制打包/解包

from aiortc.rtcrtpparameters import RTCRtcpFeedback  # 第三方 aiortc：WebRTC 协议实现
from aiortc.rtp import RtcpPacket, RtcpPsfbPacket, RtcpRtpfbPacket, unpack_remb_fci  # 第三方 aiortc：WebRTC 协议实现
from aiortc.sdp import SessionDescription  # 第三方 aiortc：WebRTC 协议实现


# 按 Offer 中对应媒体的能力添加 FIR，并安装反馈观察与必要路由
def configure_video_resilience(pc, offer_sdp, diagnostics=None):
    emit = diagnostics.event if diagnostics else (lambda *args, **kwargs: None)
    # 按 SDP MID 对应关系检查对端视频编解码器的 RTCP 反馈能力
    offered = {m.rtp.muxId:m for m in SessionDescription.parse(offer_sdp).media if m.kind=="video"}
    routes = {}
    for t in pc.getTransceivers():
        if t.kind != "video" or t.mid not in offered:
            continue
        remote = {c.payloadType:c for c in offered[t.mid].rtp.codecs}
        # 深拷贝本连接的编解码器参数，追加 FIR 不影响其他会话共享的能力列表
        t._codecs = copy.deepcopy(t._codecs)
        # 仅在对端明确支持时协商 FIR（Full Intra Request），它要求编码器刷新完整参考画面
        fir = RTCRtcpFeedback(type="ccm", parameter="fir")
        for c in t._codecs:
            peer = remote.get(c.payloadType)
            if c.mimeType in ("video/VP8","video/H264") and peer and fir in peer.rtcpFeedback:
                if fir not in c.rtcpFeedback:
                    c.rtcpFeedback.append(fir)
        _observe(t.sender, emit)
        # 记录哪些共享 DTLS 传输上的 sender 需要按 FIR 目标 SSRC 单独路由
        if fir in t._codecs[0].rtcpFeedback:
            routes.setdefault(t.sender.transport,[]).append(t.sender)
    for transport, senders in routes.items():
        _route_fir(transport, senders)


# 调用原始反馈处理后记录 NACK/PLI/FIR/REMB 与编码器实际目标码率
# 保留 aiortc 原生处理 NACK/PLI/FIR/REMB 的行为，再额外观测收到的反馈
def _observe(sender, emit):
    original = sender._handle_rtcp_packet
    async def handle(packet):
        name, fields = None, {"ssrc":sender._ssrc}
        # NACK 指明缺失的 RTP 序号；PLI/FIR 要求关键帧，REMB 报告接收端估计码率
        if isinstance(packet,RtcpRtpfbPacket) and packet.fmt==1:
            name, fields["lost"] = "nack", packet.lost
        elif isinstance(packet,RtcpPsfbPacket):
            name = {1:"pli",4:"fir",15:"remb"}.get(packet.fmt)
            if name=="remb":
                try:
                    fields["estimated_bitrate"],_ = unpack_remb_fci(packet.fci)
                except ValueError:
                    name = None
        # 先执行 aiortc 原有反馈处理，之后读取可能已改变的实际编码器目标码率
        await original(packet)
        if name:
            encoder = sender._RTCRtpSender__encoder
            emit("video.feedback",feedback=name,target_bitrate=getattr(encoder,"target_bitrate",None),**fields)
    sender._handle_rtcp_packet = handle


# 从 FIR 的 FCI 中寻找目标发送器，对相同来源和请求序号去重后转交处理
def _route_fir(transport, senders):
    # 共享 transport 上的普通 RTCP 处理先执行，再额外识别标准 FIR 的目标和请求序号
    original, last = transport._handle_rtcp_data, {}
    async def handle(data):
        await original(data)
        try:
            packets = RtcpPacket.parse(data)
        except ValueError:
            return
        for p in packets:
            # 只处理 format=4且media_ssrc=0的标准 FIR，每个 FCI 条目8字节
            if not isinstance(p,RtcpPsfbPacket) or p.fmt!=4 or p.media_ssrc!=0 or not p.fci or len(p.fci)%8:
                continue
            for offset in range(0,len(p.fci),8):
                # !IB 按网络字节序读取目标32位 SSRC 和8位序号；后余3字节为保留位
                target,sequence = struct.unpack_from("!IB",p.fci,offset)
                for sender in senders:
                    if sender._ssrc!=target:
                        continue
                    # 按反馈来源与目标组合去重同一个请求序号，限制去重表容量
                    key = (p.ssrc,target)
                    if last.get(key)==sequence:
                        continue
                    if len(last)>=32:
                        last.clear()
                    last[key]=sequence
                    await sender._handle_rtcp_packet(p)
    transport._handle_rtcp_data = handle
