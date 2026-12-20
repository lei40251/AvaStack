"""可选的 PJSUA2 静态中继。信令在 asyncio 主线程处理，媒体由 aiortc 收发。

功能：可选的 PJSUA2 静态中继 SIP 信令（来电/挂断与媒体接入）。
上游：api/app.py（启动时创建 SipEndpoint）。
下游：session/session_manager.py、sip/media.py。
"""
import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import gc  # 标准库 gc：垃圾回收
import logging  # 标准库 logging：日志记录
from ipaddress import IPv4Address  # 标准库 ipaddress：IP 地址解析

import pjsua2 as pj  # 第三方 pjsua2：PJSUA2 SIP 协议栈（可选依赖）

from ..session.session_manager import SessionLimitReached  # 项目内：会话管理器 SessionManager
from .media import SipMedia, select_media  # 项目内：SIP 媒体适配 SipMedia

LOG = logging.getLogger(__name__)


# SipCall 是 PJSUA2 呼叫对象，同时实现 Session 需要的媒体连接接口
class SipCall(pj.Call):
    # 父类构造函数绑定 PJSIP 账号与呼叫编号；self.owner 指向 SIP 端点管理器
    def __init__(self, account, call_id):
        super().__init__(account, call_id)
        self.owner = account.owner
        self.session = None
        self.connected = self.ended = False
        self.media = []

    # PJSUA2 创建本地 SDP 时回调此方法，由已创建的媒体流替换其中的地址、端口、编码与加密属性
    def onCallSdpCreated(self, prm):
        if self.media and prm.remSdp.wholeSdp:
            sdp = prm.sdp.wholeSdp
            for stream in self.media:
                sdp = stream.answer(sdp)
            prm.sdp.wholeSdp = sdp

    # 信令状态回调不是 async；通过 create_task 安排异步媒体启动或清理工作
    def onCallState(self, prm):
        state = self.getInfo().state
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
            LOG.error("SIP media failed", exc_info=task.exception())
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
        if not self.ended:
            self.hangup(pj.CallOpParam())


# Trunk 代表接受静态 SIP 中继的账号；onIncomingCall 是收到 INVITE 后的同步回调
class Trunk(pj.Account):
    def onIncomingCall(self, prm):
        owner = self.owner
        call = SipCall(self, prm.callId)
        owner.calls.add(call)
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
                    # 每种协商成功的媒体各创建一对 RTP、RTCP UDP 套接字
                    call.media.append(SipMedia(settings, "audio", audio))
                    if video:
                        call.media.append(SipMedia(settings, "video", video))
                    # 200 表示接受呼叫；容量满返回486 Busy Here，媒体端口不可用返回503
                    answer.statusCode = 200
            except SessionLimitReached:
                answer.statusCode = 486
            except OSError:
                # 说明：SIP 媒体端口不可用
                LOG.exception("SIP media port unavailable")
                answer.statusCode = 503
                if call.session:
                    asyncio.create_task(owner.sessions.close(call.session.id))
        # 真正发送 SIP 应答，若发送失败则安排已创建的 Session 回收
        try:
            call.answer(answer)
        except pj.Error:
            if call.session:
                asyncio.create_task(owner.sessions.close(call.session.id))
            # 说明：SIP 应答失败
            LOG.warning("SIP answer failed")


# SIP 端点持有 PJSUA2 Endpoint、账号、所有呼叫以及主循环轮询任务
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
        # 启动只支持静态配置的 UDP 中继端点；严格限制加密 SIP 的使用地址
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
            self.account = Trunk()
            self.account.owner = self
            self.account.create(account)
            self.accepting = True
            # poll 后台任务定期泵送 PJSIP 事件，保证回调执行于 asyncio 所在线程
            self.task = asyncio.create_task(self.poll())
        except BaseException:
            self.ep.libDestroy()
            raise

    # libHandleEvents(0) 非阻塞处理积累的信令事件，sleep 5ms 把时间交还给其他协程
    async def poll(self):
        while True:
            self.ep.libHandleEvents(0)
            await asyncio.sleep(0.005)

    # 关闭端点前先停止接听和轮询任务，销毁账号及回收已经结束的所有呼叫对象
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
