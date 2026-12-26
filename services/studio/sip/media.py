"""SIP RTP/AVP 与 SDES-SRTP 适配。音视频共用 aiortc 收发器和 Studio 帧时钟。

功能：SIP RTP/AVP 与 SDES-SRTP 媒体适配（复用 aiortc 收发器）。
上游：sip/signaling.py。
下游：media/tracks.py、renderer/protocol.py、rtc/opus_receive.py、rtc/video_send.py。
"""
import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import logging
from contextlib import asynccontextmanager
from aioice import stun, turn

import base64  # 标准库 base64：Base64 编解码
import re  # 标准库 re：正则表达式
import secrets  # 标准库 secrets：安全随机数
import socket  # 标准库 socket：网络套接字
from fractions import Fraction  # 标准库 fractions：精确分数换算

import av  # 第三方 PyAV：FFmpeg 音视频编解码
import pylibsrtp  # 第三方 pylibsrtp：SRTP/SRTCP 加解密
from aiortc import RTCRtpReceiver, RTCRtpSender, clock  # 第三方 aiortc：WebRTC 协议实现
from aiortc.codecs.h264 import H264Encoder  # 第三方 aiortc：WebRTC 协议实现
from aiortc.rtcrtpparameters import (  # 第三方 aiortc：WebRTC 协议实现
    RTCRtpCodecParameters,
    RTCRtpReceiveParameters,
    RTCRtpSendParameters,
)
from aiortc.rtcrtpreceiver import RemoteStreamTrack  # 第三方 aiortc：WebRTC 协议实现
from aiortc.rtp import RtcpPacket, RtpPacket, is_rtcp  # 第三方 aiortc：WebRTC 协议实现

from ..media.tracks import StudioTrack  # 项目内：下行媒体轨 StudioTrack
from ..renderer.protocol import SAMPLE_RATE  # 项目内：渲染协议常量/采样率
from ..rtc.opus_receive import _configure_receiver  # 项目内：Opus 接收与 FEC
from ..rtc.video_send import VideoSendPolicy  # 项目内：视频发送策略 VideoSendPolicy


class LiveH264Encoder(H264Encoder):
    """限制实时编码的 CPU 开销，分片、时间戳和关键帧仍由 aiortc 处理。"""

    # 根据分辨率及目标码率变化重建 H264 编码器，使用低延迟预设
    def _encode_frame(self, frame, force_keyframe):
        codec = self.codec
        if (codec is None or (codec.width, codec.height) != (frame.width, frame.height)
                or abs(codec.bit_rate - self.target_bitrate) > codec.bit_rate * 0.1):
            codec = av.CodecContext.create("libx264", "w")
            codec.width, codec.height = frame.width, frame.height
            codec.pix_fmt = "yuv420p"
            codec.bit_rate = self.target_bitrate
            # 视频按20fps编码，时间基使用有理数 Fraction；Baseline profile 便于 SIP 终端兼容
            codec.framerate, codec.time_base = Fraction(20), Fraction(1, 20)
            codec.profile = "Baseline"
            codec.options = {"level": "31", "tune": "zerolatency", "preset": "veryfast"}
            self.codec = codec
        # yield from 将父类生成的编码 NAL 数据逐个产出给 aiortc 的 RTP 分片逻辑
        yield from super()._encode_frame(frame, force_keyframe)


class Sdes:
    """各媒体、各方向独立使用密钥及重放窗口。仅接受无可选参数的 80 位认证套件。"""

    # 本地发送密钥包含16字节 AES 密钥和14字节盐；SDES 通过 SDP crypto 属性发送 Base64 形式
    def __init__(self, tag, remote):
        local = secrets.token_bytes(30)
        self.attribute = (f"a=crypto:{tag} AES_CM_128_HMAC_SHA1_80 inline:"
                          + base64.b64encode(local).decode("ascii") + "\r\n")
        # 为发送、接收分别创建 libsrtp 策略及独立状态，固定 AES-128 CTR 与80位认证标签的配置
        policy = pylibsrtp.Policy
        profile = policy.SRTP_PROFILE_AES128_CM_SHA1_80
        self.tx = pylibsrtp.Session(policy(key=local, ssrc_type=policy.SSRC_ANY_OUTBOUND, srtp_profile=profile))
        self.rx = pylibsrtp.Session(policy(key=remote, ssrc_type=policy.SSRC_ANY_INBOUND, srtp_profile=profile))


# 从 SIP SDP 中选择指定类型的合法媒体描述，返回媒体索引、端口、payload type 和安全属性
def select_media(sdp, peer, kind, secure=False):
    # 只向获准的对端发送，拒绝 SDP 将媒体重定向至其他主机。
    # (?m) 多行正则按 m= 开头拆出每个媒体段；第一项保存 SDP 会话级公共字段
    parts = re.split(r"(?m)^m=", sdp)
    for index, section in enumerate(parts[1:]):
        line = section.partition("\n")[0].split()
        if not line or line[0] != kind:
            continue
        # 先校验媒体行最少字段、RTP 端口及 AVP/SAVP 协议是否符合配置
        if len(line) < 4 or not re.fullmatch("[0-9]{1,5}", line[1]) or line[2] != ("RTP/SAVP" if secure else "RTP/AVP"):
            return
        crypto = None
        # 加密模式解析 a=crypto，要求唯一的合法 tag、固定加密套件和40字符 Base64 密钥
        if secure:
            match = re.search(r"^a=crypto:([1-9]\d{0,8}) AES_CM_128_HMAC_SHA1_80 inline:([A-Za-z0-9+/]{40})\r?$",
                              section, re.M)
            if not match or len(re.findall(rf"^a=crypto:{match[1]}\s", section, re.M)) != 1:
                return
            crypto = (match[1], base64.b64decode(match[2], validate=True))
        # 仅接受非特权端口；RTCP 默认使用相邻的 RTP+1
        port = int(line[1])
        if not 1024 <= port <= 65534:
            return
        # 优先查找媒体段字段，缺失时回退到 SDP 会话级字段
        def attr(pattern):
            return re.search(pattern, section, re.M | re.I) or re.search(pattern, parts[0], re.M | re.I)
        address = attr(r"^c=IN IP4 ([^\s]+)")
        direction = attr(r"^a=(sendrecv|sendonly|recvonly|inactive)\b")
        # 媒体地址应与获准的 SIP 对端一致，并满足允许 Studio 发送音视频的方向
        if not address or address[1] != peer or (direction and direction[1].lower() not in ("recvonly", "sendrecv")):
            return
        rtcp = re.search(r"^a=rtcp:(\d{1,5})(?: IN IP4 ([^\s]+))?\s*$", section, re.M)
        control = int(rtcp[1]) if rtcp else port + 1
        if not 1024 <= control <= 65535 or (rtcp and rtcp[2] and rtcp[2] != peer):
            return
        # 音频必须双向 sendrecv，仅接受静态 payload type 8 = PCMA 8kHz 单声道
        if kind == "audio":
            if direction and direction[1].lower() != "sendrecv":
                return
            mapping = re.search(r"^a=rtpmap:8\s+([^\s]+)", section, re.M | re.I)
            if "8" in line[3:] and (not mapping or mapping[1].lower() in ("pcma/8000", "pcma/8000/1")):
                return index, port, control, 8, crypto
            return
        # 视频使用96~127动态类型，要求 H264/90000、packetization-mode=1及兼容的Baseline等级
        # 优先选择与 Answer 完全相同的显式 profile，再沿用原来的兼容顺序。
        fallback = None
        for pt in line[3:]:
            if not re.fullmatch("[0-9]{2,3}", pt) or not 96 <= int(pt) <= 127:
                continue
            if not re.search(rf"^a=rtpmap:{pt} H264/90000\s*$", section, re.M | re.I):
                continue
            fmt = re.search(rf"^a=fmtp:{pt} (.+)", section, re.M | re.I)
            # 正则提取 fmtp 的键值参数，再校验 profile-level-id 的十六进制编码
            params = dict(re.findall(r"([\w-]+)\s*=\s*([^;\s]+)", fmt[1].lower())) if fmt else {}
            profile = params.get("profile-level-id", "42e01f")
            if params.get("packetization-mode") == "1" and re.fullmatch("42[0-9a-f]{4}", profile) and int(profile[-2:], 16) >= 31:
                candidate = index, port, control, int(pt), crypto
                if params.get("profile-level-id") == "42e01f":
                    return candidate
                if fallback is None:
                    fallback = candidate
        return fallback


class SipMedia:
    # 每个 SipMedia 代表音频或视频各自的一对 RTP/RTCP UDP 套接字及可选 SRTP 会话
    def __init__(self, settings, kind, offer, *, relay=None):
        self.kind = kind
        # 解包 select_media 返回的五项；星号解包 crypto 为独立的 tag 和对端密钥参数
        self.index, port, control, self.pt, crypto = offer
        self.sdes = Sdes(*crypto) if crypto else None
        self.dest = (settings.sip_peer, port)
        self.rtcp_dest = (settings.sip_peer, control)
        self.bind = settings.sip_bind
        self.relay = relay
        if relay:
            # 同步 SDP 回调只能使用已经分配好的中继。RTP 与 RTCP 端口不一定相邻。
            self.sock, self.control = relay
            self.bind = self.sock.getsockname()[0]
            self.sock.attach(self.dest)
            self.control.attach(self.rtcp_dest)
        else:
            # 最多尝试20次随机偶数端口，用于绑定 RTP 及紧邻的奇数 RTCP 端口
            for _ in range(20):
                local = 30000 + 2 * secrets.randbelow(15000)
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    self.sock.bind((self.bind, local))
                    self.control.bind((self.bind, local + 1))
                    break
                # 绑定失败立即关闭已创建的两个 socket，继续试其他端口
                except OSError:
                    self.sock.close()
                    self.control.close()
            # for 的 else 仅在未执行 break 的情况下运行，表示所有端口尝试都失败
            else:
                raise OSError("没有可用的 RTP/RTCP 端口对")
            # 非阻塞 socket 必须由当前 asyncio 循环接管读写，不能卡住其他会话
            self.sock.setblocking(False)
            self.control.setblocking(False)
        self.state = "connected"
        self._stats_id = "sip-" + kind
        self.sender = self.receiver = None
        self.policy = VideoSendPolicy(False) if kind == "video" else None
        self.task = None

    # 改写 Answer 对应的 SDP 媒体段，使用真正的本地 UDP 端口和 IP 地址
    def answer(self, sdp):
        parts = re.split(r"(?m)^m=", sdp)
        n = self.index + 1
        if n >= len(parts) or not parts[n].startswith(self.kind + " "):
            # 说明：SDP 媒体索引不匹配
            raise ValueError("SDP media index mismatch")
        # SDES 启用时声明 RTP/SAVP 并写入本端 a=crypto；否则使用明文 RTP/AVP
        profile = "RTP/SAVP" if self.sdes else "RTP/AVP"
        parts[n] = (f"{self.kind} {self.sock.getsockname()[1]} {profile} {self.pt}\r\n"
                    f"c=IN IP4 {self.bind}\r\n")
        if self.relay:
            ip, port = self.control.getsockname()
            parts[n] += f"a=rtcp:{port} IN IP4 {ip}\r\n"
        if self.sdes:
            parts[n] += self.sdes.attribute
        # 音频双向 PCMA 每包20ms；视频只向对端发送 H264 数字人画面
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

    # 读取 aiortc Sender/Receiver 的 RTP 统计，使用 hasattr 过滤不同版本可能不存在的字段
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

    async def _send_packet(self, sock, data, addr):
        if self.relay:
            sock.sendto(data, addr)
        else:
            await asyncio.get_running_loop().sock_sendto(sock, data, addr)

    async def _receive_packet(self, sock):
        if self.relay:
            return await sock.recvfrom()
        return await asyncio.get_running_loop().sock_recvfrom(sock, 8192)

    # 分辨 RTP 和 RTCP，再按相应 UDP 套接字与 SRTP/SRTCP 加密方式发送
    async def _send_rtp(self, data):
        if is_rtcp(data):
            if self.sdes:
                data = self.sdes.tx.protect_rtcp(data)
            await self._send_packet(self.control, data, self.rtcp_dest)
        else:
            if self.sdes:
                data = self.sdes.tx.protect(data)
            # 视频采用码率节奏控制，避免编码器短时间集中发送大量分片造成网络拥堵
            if self.policy:
                await self.policy.pace(len(data))
            await self._send_packet(self.sock, data, self.dest)

    # 替换默认 H264 编码器并包装下一帧编码方法，每隔约1秒请求关键帧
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
            # 编码返回一帧的全部 RTP payload 数据，用其字节量和目标码率建立发送计划
            if frame:
                self.policy.start_frame(frame.payloads, sender._RTCRtpSender__encoder.target_bitrate)
            return frame

        sender._next_encoded_frame = encode

    # 非阻塞接收 UDP 音频；只允许收到来自协商指定 IP 和端口的数据
    async def read_audio(self, receiver):
        while True:
            data, addr = await self._receive_packet(self.sock)
            if addr != self.dest:
                continue
            # 加密通话先认证解密 SRTP，再解析 RTP 头；错误密钥或无效协议包直接忽略
            try:
                packet = RtpPacket.parse(self.sdes.rx.unprotect(data) if self.sdes else data)
            except (ValueError, pylibsrtp.Error):
                continue
            # 只将协商的 PCMA payload 喂给真实 aiortc 接收解码器
            if packet.payload_type == self.pt and packet.payload:
                await receiver._handle_rtp_packet(packet, arrival_time_ms=clock.current_ms())

    # RTCP 控制包包含统计、反馈、结束等信息，按协商对端来源校验并分别交给收发端
    async def read_control(self, sender, receiver):
        while True:
            data, addr = await self._receive_packet(self.control)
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

    # 创建共享 Studio 下行媒体轨；音频所需采样率按回复流或 TTS 配置选择
    async def run(self, session):
        rate = SAMPLE_RATE if session.reply_stream else session.settings.tts_sample_rate
        track = StudioTrack(session, self.kind, rate)
        if self.kind == "video":
            # 编码落后时直接取当前时隙，避免追赶已从口型缓冲移除的旧帧。
            track.video_catchup_slots = 0
        sender = RTCRtpSender(track, self)
        receiver = None
        try:
            # 纯音频流使用 PCMA/8000 解码器及可选丢包补偿，接收音轨 attach 到同一个对话 Session
            if self.kind == "audio":
                codec = RTCRtpCodecParameters(mimeType="audio/PCMA", clockRate=8000, channels=1, payloadType=8)
                receiver = RTCRtpReceiver("audio", self)
                receiver._track = RemoteStreamTrack("audio")
                # 关联本地 RTCP SSRC，便于接收方统计和报告
                receiver._set_rtcp_ssrc(sender._ssrc)
                if session.settings.pcma_plc:
                    _configure_receiver(receiver, None, opus_fec=False, pcma_plc=True)
                await receiver.receive(RTCRtpReceiveParameters(codecs=[codec]))
                session.attach(receiver.track)
            else:
                # 视频仅发送 H264，注册码率节奏和对应的动态 payload type
                self.pace_video(sender)
                codec = RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000, payloadType=self.pt,
                                             parameters={"packetization-mode": "1", "profile-level-id": "42e01f"})
            await sender.send(RTCRtpSendParameters(codecs=[codec]))
            # TaskGroup 持续处理收端 RTP 与 RTCP，取消时一并停止相关协程
            async with asyncio.TaskGroup() as group:
                group.create_task(self.read_control(sender, receiver))
                if receiver:
                    group.create_task(self.read_audio(receiver))
        # finally 终止 aiortc 收发器及解码工作，底层 UDP 套接字由 close 关闭
        finally:
            if receiver:
                await receiver.stop()
            await sender.stop()

    async def close(self):
        # 取消并等待媒体任务完成，关闭本地 RTP 与 RTCP 端口
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.state = "closed"
        self.sock.close()
        self.control.close()


# 注册模式在接听前预分配音视频各自的 RTP、RTCP 中继，供同步 SDP 回调使用。
class SipTurnClient(turn.TurnClientUdpProtocol):
    async def refresh(self, time_to_expiry):
        # 服务端固定返回 600 秒。空闲时也要维持 UDP 映射，避免下一次呼叫出现 437。
        while True:
            await asyncio.sleep(min(self.refresh_seconds, time_to_expiry / 2))
            request = stun.Message(stun.Method.REFRESH, stun.Class.REQUEST)
            request.attributes["LIFETIME"] = self.lifetime
            try:
                response, _ = await self.request_with_retry(request)
                time_to_expiry = response.attributes.get("LIFETIME", 0)
                if not time_to_expiry:
                    raise ConnectionError("TURN 分配已失效")
                logging.debug("TURN refresh %s TTL=%s", self.relayed_address, time_to_expiry)
            except (OSError, stun.TransactionError) as exc:
                logging.error("TURN refresh %s failed: %s", self.relayed_address, exc)
                self.transport.close()
                return


async def create_relay(server, username, password, refresh_seconds):
    udp, client = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: SipTurnClient(server, username, password, 600, 500), remote_addr=server)
    try:
        udp.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, turn.UDP_SOCKET_BUFFER_SIZE)
        client.refresh_seconds = refresh_seconds
        protocol = Relay()
        # 与 aioice.create_turn_endpoint 相同的连接步骤，使用短周期刷新。
        await turn.TurnTransport(client)._connect(protocol)
        return protocol
    except BaseException:
        udp.close()
        raise


class Relay(asyncio.DatagramProtocol):
    def __init__(self):
        self.errors = 0
        self.peer = None
        self.closed = asyncio.Event()
        self.queue = asyncio.Queue(maxsize=256)

    def connection_made(self, transport):
        self.transport = transport

    def getsockname(self):
        return self.transport.get_extra_info("sockname")

    def connection_lost(self, exc):
        self.closed.set()

    def error_received(self, exc):
        self.errors += 1
        if self.errors == 1 or self.errors % 500 == 0:
            logging.error("TURN %s 发送失败 %s 次 %s", self.label, self.errors, exc)
        if "437" in str(exc):
            self.closed.set()

    def attach(self, peer):
        self.peer = peer
        self.rx = self.tx = self.errors = 0
        logging.info("%s 中继 %s 对端 %s", self.label, self.getsockname(), peer)

    def sendto(self, data, addr):
        if self.closed.is_set() or addr != self.peer:
            raise OSError("TURN 分配失效或对端不匹配")
        self.transport.sendto(data, addr)
        self.tx += 1

    def datagram_received(self, data, addr):
        if addr == self.peer and not self.queue.full():
            self.queue.put_nowait((data, addr))
            self.rx += 1
            if self.rx == 1:
                logging.info(f"{self.label} 收到对端首包，{len(data)} 字节")

    async def recvfrom(self):
        return await self.queue.get()

    def close(self):
        # 注册模式只允许一通 SIP 呼叫。摘掉旧对端并清空队列，下一通复用分配。
        logging.info(f"{self.label} 结束，提交 {self.tx} 包，发送错误 {self.errors} 次，收到 {self.rx} 包")
        self.peer = None
        self.queue = asyncio.Queue(maxsize=256)


@asynccontextmanager
async def allocate_relays(server, username, password, *, refresh_seconds=15):
    relays = {}
    try:
        async with asyncio.timeout(25):
            for kind in ("audio", "video"):
                relays[kind] = []
                for channel in ("RTP", "RTCP"):
                    protocol = await create_relay(server, username, password, refresh_seconds)
                    protocol.label = f"{kind} {channel}"
                    relays[kind].append(protocol)
                    logging.info(f"TURN {protocol.label} {protocol.getsockname()}")
        yield relays
    finally:
        active = [r for pair in relays.values() for r in pair]
        for r in active:
            r.transport.close()
        if active:
            try:
                async with asyncio.timeout(8):
                    await asyncio.gather(*(r.closed.wait() for r in active))
            except TimeoutError:
                logging.warning("等待 TURN 中继释放超时")
