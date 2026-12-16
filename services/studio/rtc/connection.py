"""WebRTC 连接的状态、统计和抓包生命周期。"""
import logging

from aiortc import RTCConfiguration, RTCPeerConnection

from .rtc_diagnostics import RtcDiagnostics


class WebRTCConnection:
    def __init__(self, ice_servers):
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=ice_servers))
        self.diagnostics = None

    def watch(self, directory, identifier):
        try:
            self.diagnostics = RtcDiagnostics(directory, identifier)
            self.diagnostics.watch(self.pc)
        except OSError:
            logging.getLogger(__name__).exception("Unable to enable RTC diagnostics for %s", identifier)
        return self.diagnostics

    @property
    def connected(self):
        return self.pc.connectionState == "connected"

    def trace_fields(self):
        return {"ice": self.pc.iceConnectionState}

    async def rtp_snapshot(self):
        fields = ("type", "kind", "ssrc", "packetsSent", "packetsReceived", "packetsLost", "jitter")
        reports = await self.pc.getStats()
        return [{key: getattr(row, key) for key in fields if hasattr(row, key)}
                for row in reports.values() if row.type.endswith("rtp")]

    async def close(self):
        try:
            await self.pc.close()
        finally:
            if self.diagnostics:
                await self.diagnostics.close()
