"""可选的 PJSUA2 静态中继。信令在 asyncio 主线程处理，媒体由 aiortc 收发。"""
import asyncio
import gc
import logging
from ipaddress import IPv4Address

import pjsua2 as pj

from ..session.session_manager import SessionLimitReached
from .media import SipMedia, select_media

LOG = logging.getLogger(__name__)


class SipCall(pj.Call):
    def __init__(self, account, call_id):
        super().__init__(account, call_id)
        self.owner = account.owner
        self.session = None
        self.connected = self.ended = False
        self.media = []

    def onCallSdpCreated(self, prm):
        if self.media and prm.remSdp.wholeSdp:
            sdp = prm.sdp.wholeSdp
            for stream in self.media:
                sdp = stream.answer(sdp)
            prm.sdp.wholeSdp = sdp

    def onCallState(self, prm):
        state = self.getInfo().state
        self.connected = state == pj.PJSIP_INV_STATE_CONFIRMED
        if state == pj.PJSIP_INV_STATE_DISCONNECTED:
            self.ended = True
            self.owner.calls.discard(self)
            if self.session and not self.session.closed:
                asyncio.create_task(self.owner.sessions.close(self.session.id))
        elif self.connected and self.session and not self.session.closed:
            for stream in self.media:
                if stream.task is None:
                    stream.task = asyncio.create_task(stream.run(self.session))
                    stream.task.add_done_callback(self.media_done)

    def media_done(self, task):
        if not task.cancelled() and task.exception():
            LOG.error("SIP media failed", exc_info=task.exception())
            if self.session and not self.session.closed:
                asyncio.create_task(self.owner.sessions.close(self.session.id))

    def trace_fields(self):
        return {"transport": "sip"}

    async def rtp_snapshot(self):
        return [row for stream in self.media for row in await stream.snapshot()]

    async def close(self):
        await asyncio.gather(*(stream.close() for stream in self.media))
        self.media.clear()
        self.session = None
        if not self.ended:
            self.hangup(pj.CallOpParam())


class Trunk(pj.Account):
    def onIncomingCall(self, prm):
        owner = self.owner
        call = SipCall(self, prm.callId)
        owner.calls.add(call)
        answer = pj.CallOpParam(True)
        answer.opt.audioCount = 1
        # 保留 PJSUA2 协商所需的音频占位，实际端口由 onCallSdpCreated 填写。
        answer.opt.videoCount = 0
        # 仅按 UDP 实际来源筛选，不信任 From 头中的地址。
        if prm.rdata.srcAddress.rsplit(":", 1)[0] != owner.settings.sip_peer:
            answer.statusCode = 403
        elif not owner.accepting:
            answer.statusCode = 503
        else:
            try:
                settings = owner.settings
                sdp = prm.rdata.wholeMsg.partition("\r\n\r\n")[2]
                audio = select_media(sdp, settings.sip_peer, "audio", settings.sip_srtp)
                video = (settings.direct_render_url and settings.render_reply_streaming
                         and select_media(sdp, settings.sip_peer, "video", settings.sip_srtp))
                if not audio:
                    answer.statusCode = 488
                else:
                    call.session = owner.sessions.create(lambda: call, owner.providers, settings,
                                                         auto=True, video=bool(video))
                    call.media.append(SipMedia(settings, "audio", audio))
                    if video:
                        call.media.append(SipMedia(settings, "video", video))
                    answer.statusCode = 200
            except SessionLimitReached:
                answer.statusCode = 486
            except OSError:
                LOG.exception("SIP media port unavailable")
                answer.statusCode = 503
                if call.session:
                    asyncio.create_task(owner.sessions.close(call.session.id))
        try:
            call.answer(answer)
        except pj.Error:
            if call.session:
                asyncio.create_task(owner.sessions.close(call.session.id))
            LOG.warning("SIP answer failed")


class SipEndpoint:
    def __init__(self, settings, sessions, providers):
        self.settings, self.sessions, self.providers = settings, sessions, providers
        self.calls = set()
        self.accepting = False
        self.account = None
        self.ep = pj.Endpoint()

    def start(self):
        settings = self.settings
        bind = str(IPv4Address(settings.sip_bind))
        peer = IPv4Address(settings.sip_peer)
        if settings.sip_srtp and not (peer.is_loopback and IPv4Address(bind).is_loopback):
            raise ValueError("SDES 密钥随 UDP 信令传输，当前仅允许本机回环")
        if not 1 <= settings.sip_port <= 65535 or bind == "0.0.0.0" or peer.is_unspecified:
            raise ValueError("SIP 需要明确的监听地址、端口和对端 IPv4")
        self.ep.libCreate()
        try:
            cfg = pj.EpConfig()
            cfg.uaConfig.threadCnt = 0
            cfg.uaConfig.mainThreadOnly = True
            cfg.uaConfig.maxCalls = min(settings.max_sessions, cfg.uaConfig.maxCalls)
            cfg.logConfig.level = cfg.logConfig.consoleLevel = 1
            self.ep.libInit(cfg)
            udp = pj.TransportConfig()
            udp.port = settings.sip_port
            udp.boundAddress = udp.publicAddress = bind
            transport = self.ep.transportCreate(pj.PJSIP_TRANSPORT_UDP, udp)
            self.ep.libStart()
            self.ep.audDevManager().setNoDev()
            for codec in self.ep.codecEnum2():
                self.ep.codecSetPriority(codec.codecId, 255 if codec.codecId.upper().startswith("PCMA/") else 0)
            account = pj.AccountConfig()
            account.idUri = "sip:studio@" + bind
            account.sipConfig.transportId = transport
            # 第三方媒体模式，PJSUA2 不绑定真实 RTP/RTCP 端口，也不回送音频。
            account.mediaConfig.useLoopMedTp = True
            account.mediaConfig.enableLoopback = False
            if settings.sip_srtp:
                account.mediaConfig.srtpUse = pj.PJMEDIA_SRTP_MANDATORY
                account.mediaConfig.srtpSecureSignaling = 0  # 仅限上方校验过的 loopback
            self.account = Trunk()
            self.account.owner = self
            self.account.create(account)
            self.accepting = True
            self.task = asyncio.create_task(self.poll())
        except BaseException:
            self.ep.libDestroy()
            raise

    async def poll(self):
        while True:
            self.ep.libHandleEvents(0)
            await asyncio.sleep(0.005)

    async def stop(self):
        self.accepting = False
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.account.shutdown()
        self.account = None
        self.calls.clear()
        # SWIG 的媒体端口和呼叫析构需要 PJLIB，先让已结束协程释放引用并清理循环。
        await asyncio.sleep(0)
        gc.collect()
        self.ep.libDestroy()
        self.ep = None
