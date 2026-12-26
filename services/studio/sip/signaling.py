"""PJSUA2 静态中继或 SBC 注册。信令在 asyncio 主线程处理，媒体由 aiortc 收发。

功能：PJSUA2 静态中继或 SBC 注册 SIP 信令（来电/挂断与媒体接入）。
上游：api/app.py（启动时创建 SipEndpoint）。
下游：session/session_manager.py、sip/media.py。
"""
import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import re
from contextlib import asynccontextmanager, AsyncExitStack
import gc  # 标准库 gc：垃圾回收
import logging  # 标准库 logging：日志记录
from ipaddress import IPv4Address  # 标准库 ipaddress：IP 地址解析

import pjsua2 as pj  # 第三方 pjsua2：PJSUA2 SIP 协议栈（可选依赖）

from ..session.session_manager import SessionLimitReached  # 项目内：会话管理器 SessionManager
from .media import SipMedia, select_media, allocate_relays  # 项目内：SIP 媒体适配 SipMedia

LOG = logging.getLogger(__name__)


def _number(uri):
    # 只提取 URI 用户部分，不记录显示名、密码或其他 SIP 头。
    match = re.search(r"(?:sips?|tel):([^@;:>\s]+)", uri, re.I)
    return match[1][:80] if match else "-"


# SipCall 是 PJSUA2 呼叫对象，同时实现 Session 需要的媒体连接接口
class SipCall(pj.Call):
    # 父类构造函数绑定 PJSIP 账号与呼叫编号；self.owner 指向 SIP 端点管理器
    def __init__(self, account, call_id):
        super().__init__(account, call_id)
        self.owner = account.owner
        self.session = None
        self.connected = self.ended = False
        self.media = []
        self.end_reason = ""
        info = self.getInfo()
        self.label = f"[SIP] Call-ID={info.callIdString!r}"
        LOG.info("%s 收到 INVITE 来电，主叫=%s 被叫=%s", self.label,
                 _number(info.remoteUri), _number(info.localUri))

    # PJSUA2 创建本地 SDP 时回调此方法，由已创建的媒体流替换其中的地址、端口、编码与加密属性
    def onCallSdpCreated(self, prm):
        # 长 INVITE 的 remSdp.wholeSdp 可能为空。媒体已从原始 INVITE 校验、创建，
        # 只需检查待改写的本地 SDP，避免发出 PJSIP 默认的 m=video 0。
        if self.media and prm.sdp.wholeSdp:
            sdp = prm.sdp.wholeSdp
            for stream in self.media:
                sdp = stream.answer(sdp)
            prm.sdp.wholeSdp = sdp

    def onCallTsxState(self, prm):
        # PJSIP 可能将 H264 映射回 Offer 中排在首位的 PT。以实际 TX 为准，在 ACK 前同步。
        event = prm.e.body.tsxState
        if event.type == pj.PJSIP_EVENT_RX_MSG:
            self.note_request(event.src.rdata.wholeMsg)
        if event.type == pj.PJSIP_EVENT_TX_MSG:
            msg = event.src.tdata.wholeMsg
            if msg.startswith("SIP/2.0 200") and "m=audio " in msg:
                sections = re.split("(?m)^m=", msg)[1:]
                for stream in self.media:
                    if stream.kind != "video" or stream.task or stream.index >= len(sections):
                        continue
                    section = sections[stream.index]
                    fields = section.splitlines()[0].split()
                    if len(fields) < 4 or fields[0] != "video" or fields[1] == "0":
                        continue
                    pt = fields[3]
                    if (pt.isdecimal() and 0 <= int(pt) < 128 and
                            re.search(f"(?im)^a=rtpmap:{pt} +H264/90000[ \t\r]*$", section)):
                        LOG.info("%s H264 协商 PT=%s，实际发送 PT=%s", self.label, stream.pt, pt)
                        stream.pt = int(pt)

    def note_request(self, message):
        if message.startswith("BYE "):
            self.end_reason = "对端挂断 BYE"
        elif message.startswith("CANCEL "):
            self.end_reason = "对端取消 CANCEL"

    # 信令状态回调不是 async；通过 create_task 安排异步媒体启动或清理工作
    def onCallState(self, prm):
        info = self.getInfo()
        state = info.state
        # 断开回调可能早于事务回调，优先读取触发状态变化的请求。
        if state == pj.PJSIP_INV_STATE_DISCONNECTED:
            if prm.e.type == pj.PJSIP_EVENT_RX_MSG:
                self.note_request(prm.e.body.rxMsg.rdata.wholeMsg)
            elif prm.e.type == pj.PJSIP_EVENT_TSX_STATE:
                event = prm.e.body.tsxState
                if event.type == pj.PJSIP_EVENT_RX_MSG:
                    self.note_request(event.src.rdata.wholeMsg)
            duration = info.connectDuration
            LOG.info("%s 通话结束 DISCONNECTED，%s，状态=%s %r，接通时长=%.2f 秒",
                     self.label, self.end_reason or "连接断开", info.lastStatusCode,
                     info.lastReason, duration.sec + duration.msec / 1000)
        elif state == pj.PJSIP_INV_STATE_CONFIRMED:
            if not self.connected:
                LOG.info("%s 通话已接通 CONFIRMED（ACK）", self.label)
        else:
            LOG.info("%s 呼叫状态=%s，状态码=%s", self.label, info.stateText, info.lastStatusCode)
        # CONFIRMED 代表 INVITE/ACK 协商已确认；DISCONNECTED 表示电话断开
        self.connected = state == pj.PJSIP_INV_STATE_CONFIRMED
        if state == pj.PJSIP_INV_STATE_DISCONNECTED:
            self.ended = True
            # 从端点保存的呼叫集合移除对象，再由共享 SessionManager 关闭业务会话
            self.owner.calls.discard(self)
            if self.session and not self.session.closed:
                asyncio.create_task(self.owner.sessions.close(self.session.id))
        # 呼叫首次确认后才启动每条音频或视频流的后台 RTP 任务，重复事件不会启动两次
        elif self.connected and self.session and not self.session.closed:
            for stream in self.media:
                if stream.task is None:
                    stream.task = asyncio.create_task(stream.run(self.session))
                    # 注册任务完成回调，以便媒体错误时自动结束对应 SIP 会话
                    stream.task.add_done_callback(self.media_done)

    def media_done(self, task):
        # 只有异常退出的媒体任务才触发故障清理；取消是会话关闭时预期发生的情况
        if not task.cancelled() and task.exception():
            LOG.error("%s 媒体任务失败", self.label, exc_info=task.exception())
            if self.session and not self.session.closed:
                asyncio.create_task(self.owner.sessions.close(self.session.id))

    # 诊断字段标记传输为 SIP，与 WebRTC 区分
    def trace_fields(self):
        return {"transport": "sip"}

    # 组合列表推导式等待所有媒体流的 RTP 统计并扁平化成一份报告
    async def rtp_snapshot(self):
        return [row for stream in self.media for row in await stream.snapshot()]

    # 关闭音频和视频流后清空引用；如果对端尚未挂断，则通知 PJSUA2 发起挂断
    async def close(self):
        await asyncio.gather(*(stream.close() for stream in self.media))
        self.media.clear()
        self.session = None
        LOG.info("%s SIP 媒体资源已释放", self.label)
        if not self.ended:
            self.end_reason = "本端挂断"
            LOG.info("%s 本端发起挂断", self.label)
            self.hangup(pj.CallOpParam())


# 静态中继和注册账号共用来电处理，只有注册模式会收到注册状态回调。
class Trunk(pj.Account):
    def onRegState(self, prm):
        success = 200 <= prm.code < 300
        if success:
            action = ("注销成功" if not prm.expiration else
                      "续期成功" if self.owner.registered else "注册成功")
            self.owner.registered = bool(prm.expiration)
        else:
            action = "注册状态更新"
        LOG.log(logging.INFO if success else logging.WARNING,
                "[SIP] 分机=%s %s REGISTER %s %s，有效期 %s 秒",
                self.owner.settings.sip_registration["username"], action, prm.code,
                prm.reason, prm.expiration)
        if 200 <= prm.code < 300 and prm.expiration == 0:
            self.owner.unregistered.set()

    def onIncomingCall(self, prm):
        owner = self.owner
        call = SipCall(self, prm.callId)
        owner.calls.add(call)
        LOG.info("%s 信令来源=%s", call.label, prm.rdata.srcAddress)
        # 构造呼叫应答参数；PJSUA2 只提供信令协商占位，下面会建立独立 UDP 媒体端点
        answer = pj.CallOpParam(True)
        answer.opt.audioCount = 1
        # 保留 PJSUA2 协商所需的音频占位，实际端口由 onCallSdpCreated 填写。
        answer.opt.videoCount = 0
        # 仅按 UDP 实际来源筛选，不信任 From 头中的地址。
        if prm.rdata.srcAddress.rsplit(":", 1)[0] != owner.settings.sip_peer:
            answer.statusCode = 403
        elif not owner.accepting:
            answer.statusCode = 503
        elif owner.relays and owner.relays["audio"][0].peer is not None:
            # 旧会话释放媒体后才能复用中继，不限制其他 WebRTC 会话。
            answer.statusCode = 486
        else:
            try:
                settings = owner.settings
                # partition 将 SIP 消息头与 SDP 正文按空行切开，取第3项正文
                sdp = prm.rdata.wholeMsg.partition("\r\n\r\n")[2]
                # 选择符合允许地址、协议及编解码器的音频，视频仅在实时渲染配置允许时启用
                audio = select_media(sdp, settings.sip_peer, "audio", settings.sip_srtp)
                video = (settings.direct_render_url and settings.render_reply_streaming
                         and select_media(sdp, settings.sip_peer, "video", settings.sip_srtp))
                # 没有兼容音频返回488 Not Acceptable Here；有效音频才创建实际会话
                if not audio:
                    answer.statusCode = 488
                else:
                    # 将 SipCall 注入共享 SessionManager，因此自动语音识别与 WebRTC 使用同一套业务处理
                    call.session = owner.sessions.create(lambda: call, owner.providers, settings,
                                                         video=bool(video))
                    call.label += f" session={call.session.id}"
                    # 每种协商成功的媒体各创建一对 RTP、RTCP UDP 套接字
                    call.media.append(owner.media_factory(settings, "audio", audio))
                    if video:
                        call.media.append(owner.media_factory(settings, "video", video))
                    # 200 表示接受呼叫；容量满返回486 Busy Here，媒体端口不可用返回503
                    answer.statusCode = 200
            except SessionLimitReached:
                answer.statusCode = 486
            except OSError:
                # 说明：SIP 媒体端口不可用
                LOG.exception("%s 媒体端口不可用", call.label)
                answer.statusCode = 503
                if call.session:
                    asyncio.create_task(owner.sessions.close(call.session.id))
        # 真正发送 SIP 应答，若发送失败则安排已创建的 Session 回收
        try:
            if answer.statusCode != 200:
                reason = {403: "来源未获准", 486: "线路忙或会话已满", 488: "无兼容音频",
                          503: "未开放接听或媒体不可用"}[answer.statusCode]
                call.end_reason = "本端拒接"
                LOG.warning("%s 拒接 INVITE，状态码=%s，%s", call.label, answer.statusCode, reason)
            call.answer(answer)
            if answer.statusCode == 200:
                LOG.info("%s 接受来电 INVITE 200 OK，音频=PCMA，视频=%s，传输=%s",
                         call.label, "H264" if video else "无",
                         "TURN" if owner.relays else "直连")
        except pj.Error:
            if call.session:
                asyncio.create_task(owner.sessions.close(call.session.id))
            # 说明：SIP 应答失败
            LOG.exception("%s 应答失败，状态码=%s", call.label, answer.statusCode)


# SIP 端点持有 PJSUA2 Endpoint、账号、所有呼叫以及主循环轮询任务
class SipEndpoint:

    def __init__(self, settings, sessions, providers):
        self.settings, self.sessions, self.providers = settings, sessions, providers
        self.calls = set()
        self.accepting = False
        self.account = None
        self.ep = pj.Endpoint()
        self.relays = {}
        self.registered = False
        self.unregistered = asyncio.Event()
        self.unregister_task = None

    def media_factory(self, settings, kind, offer):
        return SipMedia(settings, kind, offer, relay=self.relays.get(kind))

    @asynccontextmanager
    async def running(self):
        # 先准备中继再发 REGISTER。启动失败或退出时按相反顺序回收。
        async with AsyncExitStack() as stack:
            if self.settings.sip_registration:
                turn = self.settings.sip_registration["turn"]
                self.relays = await stack.enter_async_context(allocate_relays(
                    turn["server"], turn["username"], turn["credential"],
                    refresh_seconds=turn["refresh_seconds"]))
            self.start()
            try:
                yield
            finally:
                await self.stop()

    async def unregister(self):
        # 等待注销响应期间必须继续轮询 PJSIP，不能提前销毁账号。
        try:
            self.account.setRegistration(False)
            await asyncio.wait_for(self.unregistered.wait(), 3)
        except (pj.Error, TimeoutError):
            LOG.warning("未确认 SIP 注销，请检查 SBC 注册状态")

    def create_account(self, config):
        sip = self.settings.sip_registration
        if sip:
            # PJSUA2 在账号创建时自动注册，并按协商的有效期续约。
            config.idUri = f"sip:{sip['username']}@{sip['domain']}"
            config.regConfig.registrarUri = f"sip:{sip['domain']}"
            config.regConfig.timeoutSec = sip["expires"]
            config.sipConfig.proxies.append(f"sip:{sip['host']}:{sip['port']};transport=udp;lr")
            config.sipConfig.authCreds.append(pj.AuthCredInfo(
                "digest", "*", sip["auth_username"], 0, sip["password"]))
        self.account = Trunk()
        self.account.owner = self
        self.account.create(config)

    def start(self):
        settings = self.settings
        bind = str(IPv4Address(settings.sip_bind))
        peer = IPv4Address(settings.sip_peer)
        if settings.sip_srtp and not (peer.is_loopback and IPv4Address(bind).is_loopback):
            raise ValueError("SDES 密钥随 UDP 信令传输，当前仅允许本机回环")
        # 启动 UDP 信令端点；严格限制加密 SIP 的使用地址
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
            # 初始化 PJSUA2 第三方媒体模式与日志级别，信令由当前事件循环定期处理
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
            # 绑定自定义 Trunk 账号，初始化完成后才允许新呼叫
            self.create_account(account)
            self.accepting = True
            # poll 后台任务定期泵送 PJSIP 事件，保证回调执行于 asyncio 所在线程
            self.task = asyncio.create_task(self.poll())
        except BaseException:
            self.ep.libDestroy()
            raise

    # libHandleEvents(0) 非阻塞处理积累的信令事件，sleep 5ms 把时间交还给其他协程
    async def poll(self):
        relays = [r for pair in self.relays.values() for r in pair]
        while True:
            self.ep.libHandleEvents(0)
            if self.accepting and any(r.closed.is_set() for r in relays):
                # 中继失效时只停 SIP，避免应答失效的 SDP 或中断其他 WebRTC 会话。
                self.accepting = False
                LOG.error("TURN 中继已断开，停止 SIP 接听并注销")
                self.unregister_task = asyncio.create_task(self.unregister())
                for call in list(self.calls):
                    if call.session:
                        asyncio.create_task(self.sessions.close(call.session.id))
            await asyncio.sleep(0.005)

    # 关闭端点前先停止接听和轮询任务，销毁账号及回收已经结束的所有呼叫对象
    async def stop(self):
        self.accepting = False
        if self.settings.sip_registration:
            if self.unregister_task is None:
                self.unregister_task = asyncio.create_task(self.unregister())
            await self.unregister_task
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
