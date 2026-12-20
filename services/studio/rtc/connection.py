"""WebRTC 连接的状态、统计和抓包生命周期。

功能：WebRTCConnection：连接状态、统计与抓包生命周期。
上游：api/webrtc.py。
下游：rtc/capture.py。
"""
import logging  # 标准库 logging：日志记录

from aiortc import RTCConfiguration, RTCPeerConnection  # 第三方 aiortc：WebRTC 协议实现

from .capture import RtcDiagnostics  # 项目内：RTC 抓包诊断 RtcDiagnostics


# WebRTCConnection 实现媒体连接统一接口；内部用 aiortc RTCPeerConnection 管理 ICE 与 DTLS-SRTP
class WebRTCConnection:
    def __init__(self, ice_servers):
        # 将服务端 ICE 服务器列表交给 RTCConfiguration（可为空）
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=ice_servers))
        self.diagnostics = None

    # 仅在启用诊断时按会话创建抓包对象；写盘异常只记日志，不阻止连接
    def watch(self, directory, identifier):
        try:
            self.diagnostics = RtcDiagnostics(directory, identifier)
            self.diagnostics.watch(self.pc)
        except OSError:
            # 说明：无法为 %s 启用 RTC 诊断
            logging.getLogger(__name__).exception("Unable to enable RTC diagnostics for %s", identifier)
        return self.diagnostics

    # @property 让 Session 直接读取是否已经完成 WebRTC 连接协商
    @property
    def connected(self):
        return self.pc.connectionState == "connected"

    # ICE 状态用于诊断媒体地址候选的连接情况
    def trace_fields(self):
        return {"ice": self.pc.iceConnectionState}

    # getStats 异步获取 aiortc 的统计报告；仅提取入站/出站 RTP 相关记录与实际存在的字段
    async def rtp_snapshot(self):
        fields = ("type", "kind", "ssrc", "packetsSent", "packetsReceived", "packetsLost", "jitter")
        reports = await self.pc.getStats()
        return [{key: getattr(row, key) for key in fields if hasattr(row, key)}
                for row in reports.values() if row.type.endswith("rtp")]

    # 关闭 PeerConnection；finally 保证诊断线程有机会写完剩余数据
    async def close(self):
        try:
            await self.pc.close()
        finally:
            if self.diagnostics:
                await self.diagnostics.close()
