"""SIP RTP/AVP 与 SDES-SRTP 适配。音视频共用 aiortc 收发器和 Studio 帧时钟。"""
import asyncio
import base64
import re
import secrets
import socket
from fractions import Fraction

import av
import pylibsrtp
from aiortc import RTCRtpReceiver, RTCRtpSender, clock
from aiortc.codecs.h264 import H264Encoder
from aiortc.rtcrtpparameters import (
    RTCRtpCodecParameters,
    RTCRtpReceiveParameters,
    RTCRtpSendParameters,
)
from aiortc.rtcrtpreceiver import RemoteStreamTrack
from aiortc.rtp import RtcpPacket, RtpPacket, is_rtcp

from ..media.tracks import StudioTrack
from ..renderer.protocol import SAMPLE_RATE
from ..rtc.opus_receive import _configure_receiver
from ..rtc.video_send import VideoSendPolicy


class LiveH264Encoder(H264Encoder):
    """限制实时编码的 CPU 开销，分片、时间戳和关键帧仍由 aiortc 处理。"""

    def _encode_frame(self, frame, force_keyframe):
        codec = self.codec
        if (codec is None or (codec.width, codec.height) != (frame.width, frame.height)
                or abs(codec.bit_rate - self.target_bitrate) > codec.bit_rate * 0.1):
            codec = av.CodecContext.create("libx264", "w")
            codec.width, codec.height = frame.width, frame.height
            codec.pix_fmt = "yuv420p"
            codec.bit_rate = self.target_bitrate
            codec.framerate, codec.time_base = Fraction(20), Fraction(1, 20)
            codec.profile = "Baseline"
            codec.options = {"level": "31", "tune": "zerolatency", "preset": "veryfast"}
            self.codec = codec
        yield from super()._encode_frame(frame, force_keyframe)


class Sdes:
    """各媒体、各方向独立使用密钥及重放窗口。仅接受无可选参数的 80 位认证套件。"""

    def __init__(self, tag, remote):
        local = secrets.token_bytes(30)
        self.attribute = (f"a=crypto:{tag} AES_CM_128_HMAC_SHA1_80 inline:"
                          + base64.b64encode(local).decode("ascii") + "\r\n")
        policy = pylibsrtp.Policy
        profile = policy.SRTP_PROFILE_AES128_CM_SHA1_80
        self.tx = pylibsrtp.Session(policy(key=local, ssrc_type=policy.SSRC_ANY_OUTBOUND, srtp_profile=profile))
        self.rx = pylibsrtp.Session(policy(key=remote, ssrc_type=policy.SSRC_ANY_INBOUND, srtp_profile=profile))


def select_media(sdp, peer, kind, secure=False):
    # 只向获准的对端发送，拒绝 SDP 将媒体重定向至其他主机。
    parts = re.split(r"(?m)^m=", sdp)
    for index, section in enumerate(parts[1:]):
        line = section.partition("\n")[0].split()
        if not line or line[0] != kind:
            continue
        if len(line) < 4 or not re.fullmatch("[0-9]{1,5}", line[1]) or line[2] != ("RTP/SAVP" if secure else "RTP/AVP"):
            return
        crypto = None
        if secure:
            match = re.search(r"^a=crypto:([1-9]\d{0,8}) AES_CM_128_HMAC_SHA1_80 inline:([A-Za-z0-9+/]{40})\r?$",
                              section, re.M)
            if not match or len(re.findall(rf"^a=crypto:{match[1]}\s", section, re.M)) != 1:
                return
            crypto = (match[1], base64.b64decode(match[2], validate=True))
        port = int(line[1])
        if not 1024 <= port <= 65534:
            return
        def attr(pattern):
            return re.search(pattern, section, re.M | re.I) or re.search(pattern, parts[0], re.M | re.I)
        address = attr(r"^c=IN IP4 ([^\s]+)")
        direction = attr(r"^a=(sendrecv|sendonly|recvonly|inactive)\b")
        if not address or address[1] != peer or (direction and direction[1].lower() not in ("recvonly", "sendrecv")):
            return
        rtcp = re.search(r"^a=rtcp:(\d{1,5})(?: IN IP4 ([^\s]+))?\s*$", section, re.M)
        control = int(rtcp[1]) if rtcp else port + 1
        if not 1024 <= control <= 65535 or (rtcp and rtcp[2] and rtcp[2] != peer):
            return
        if kind == "audio":
            if direction and direction[1].lower() != "sendrecv":
                return
            mapping = re.search(r"^a=rtpmap:8\s+([^\s]+)", section, re.M | re.I)
            if "8" in line[3:] and (not mapping or mapping[1].lower() in ("pcma/8000", "pcma/8000/1")):
                return index, port, control, 8, crypto
            return
        for pt in line[3:]:
            if not re.fullmatch("[0-9]{2,3}", pt) or not 96 <= int(pt) <= 127:
                continue
            if not re.search(rf"^a=rtpmap:{pt} H264/90000\s*$", section, re.M | re.I):
                continue
            fmt = re.search(rf"^a=fmtp:{pt} (.+)", section, re.M | re.I)
            params = dict(re.findall(r"([\w-]+)\s*=\s*([^;\s]+)", fmt[1].lower())) if fmt else {}
            profile = params.get("profile-level-id", "42e01f")
            if params.get("packetization-mode") == "1" and re.fullmatch("42[0-9a-f]{4}", profile) and int(profile[-2:], 16) >= 31:
                return index, port, control, int(pt), crypto
        return


class SipMedia:
    def __init__(self, settings, kind, offer):
        self.kind = kind
        self.index, port, control, self.pt, crypto = offer
        self.sdes = Sdes(*crypto) if crypto else None
        self.dest = (settings.sip_peer, port)
        self.rtcp_dest = (settings.sip_peer, control)
        self.bind = settings.sip_bind
        for _ in range(20):
            local = 30000 + 2 * secrets.randbelow(15000)
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                self.sock.bind((self.bind, local))
                self.control.bind((self.bind, local + 1))
                break
            except OSError:
                self.sock.close()
                self.control.close()
        else:
            raise OSError("没有可用的 RTP/RTCP 端口对")
        self.sock.setblocking(False)
        self.control.setblocking(False)
        self.state = "connected"
        self._stats_id = "sip-" + kind
        self.sender = self.receiver = None
        self.policy = VideoSendPolicy(False) if kind == "video" else None
        self.task = None

    def answer(self, sdp):
        parts = re.split(r"(?m)^m=", sdp)
        n = self.index + 1
        if n >= len(parts) or not parts[n].startswith(self.kind + " "):
            raise ValueError("SDP media index mismatch")
        profile = "RTP/SAVP" if self.sdes else "RTP/AVP"
        parts[n] = (f"{self.kind} {self.sock.getsockname()[1]} {profile} {self.pt}\r\n"
                    f"c=IN IP4 {self.bind}\r\n")
        if self.sdes:
            parts[n] += self.sdes.attribute
        if self.kind == "audio":
            parts[n] += "a=rtpmap:8 PCMA/8000\r\na=ptime:20\r\na=sendrecv\r\n"
        else:
            parts[n] += (f"a=rtpmap:{self.pt} H264/90000\r\n"
                         f"a=fmtp:{self.pt} packetization-mode=1;profile-level-id=42e01f\r\na=sendonly\r\n")
        return "m=".join(parts)

    # 每对套接字只对应一条媒体，无需 DTLS/BUNDLE 的路由表。
    def _register_rtp_sender(self, sender, parameters):
        self.sender = sender

    def _register_rtp_receiver(self, receiver, parameters):
        self.receiver = receiver

    def _unregister_rtp_sender(self, sender):
        self.sender = None

    def _unregister_rtp_receiver(self, receiver):
        self.receiver = None

    def _get_stats(self):
        return {}

    async def snapshot(self):
        rows = []
        for endpoint in (self.sender, self.receiver):
            if endpoint:
                for stat in (await endpoint.getStats()).values():
                    if stat.type in ("inbound-rtp", "outbound-rtp"):
                        rows.append({k: getattr(stat, k) for k in (
                            "type", "kind", "ssrc", "packetsReceived", "packetsLost", "packetsSent", "jitter"
                        ) if hasattr(stat, k)})
        return rows

    async def _send_rtp(self, data):
        loop = asyncio.get_running_loop()
        if is_rtcp(data):
            if self.sdes:
                data = self.sdes.tx.protect_rtcp(data)
            await loop.sock_sendto(self.control, data, self.rtcp_dest)
        else:
            if self.sdes:
                data = self.sdes.tx.protect(data)
            if self.policy:
                await self.policy.pace(len(data))
            await loop.sock_sendto(self.sock, data, self.dest)

    def pace_video(self, sender):
        sender._RTCRtpSender__encoder = LiveH264Encoder()
        original = sender._next_encoded_frame
        last_key = -1.0
        loop = asyncio.get_running_loop()

        async def encode(codec):
            nonlocal last_key
            if loop.time() - last_key >= 1:
                sender._send_keyframe()
                last_key = loop.time()
            frame = await original(codec)
            if frame:
                self.policy.start_frame(frame.payloads, sender._RTCRtpSender__encoder.target_bitrate)
            return frame

        sender._next_encoded_frame = encode

    async def read_audio(self, receiver):
        loop = asyncio.get_running_loop()
        while True:
            data, addr = await loop.sock_recvfrom(self.sock, 8192)
            if addr != self.dest:
                continue
            try:
                packet = RtpPacket.parse(self.sdes.rx.unprotect(data) if self.sdes else data)
            except (ValueError, pylibsrtp.Error):
                continue
            if packet.payload_type == self.pt and packet.payload:
                await receiver._handle_rtp_packet(packet, arrival_time_ms=clock.current_ms())

    async def read_control(self, sender, receiver):
        loop = asyncio.get_running_loop()
        while True:
            data, addr = await loop.sock_recvfrom(self.control, 8192)
            if addr != self.rtcp_dest:
                continue
            try:
                packets = RtcpPacket.parse(self.sdes.rx.unprotect_rtcp(data) if self.sdes else data)
            except (ValueError, pylibsrtp.Error):
                continue
            for packet in packets:
                await sender._handle_rtcp_packet(packet)
                if receiver:
                    await receiver._handle_rtcp_packet(packet)

    async def run(self, session):
        rate = SAMPLE_RATE if session.reply_stream else session.settings.tts_sample_rate
        track = StudioTrack(session, self.kind, rate)
        if self.kind == "video":
            # 编码落后时直接取当前时隙，避免追赶已从口型缓冲移除的旧帧。
            track.video_catchup_slots = 0
        sender = RTCRtpSender(track, self)
        receiver = None
        try:
            if self.kind == "audio":
                codec = RTCRtpCodecParameters(mimeType="audio/PCMA", clockRate=8000, channels=1, payloadType=8)
                receiver = RTCRtpReceiver("audio", self)
                receiver._track = RemoteStreamTrack("audio")
                receiver._set_rtcp_ssrc(sender._ssrc)
                if session.settings.pcma_plc:
                    _configure_receiver(receiver, None, opus_fec=False, pcma_plc=True)
                await receiver.receive(RTCRtpReceiveParameters(codecs=[codec]))
                session.attach(receiver.track)
            else:
                self.pace_video(sender)
                codec = RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000, payloadType=self.pt,
                                             parameters={"packetization-mode": "1", "profile-level-id": "42e01f"})
            await sender.send(RTCRtpSendParameters(codecs=[codec]))
            async with asyncio.TaskGroup() as group:
                group.create_task(self.read_control(sender, receiver))
                if receiver:
                    group.create_task(self.read_audio(receiver))
        finally:
            if receiver:
                await receiver.stop()
            await sender.stop()

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.state = "closed"
        self.sock.close()
        self.control.close()
