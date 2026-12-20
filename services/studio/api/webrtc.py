"""SDP 协商、媒体轨注册和连接级策略。

功能：处理 /api/rtc 的 SDP 协商，创建会话与 WebRTC 连接，并装配 RTC 编解码/纠错策略。
上游：api/app.py（注册路由）；浏览器 POST /api/rtc。
下游：session/session_manager.py、rtc/*、providers/errors.py、renderer/protocol.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import json  # 标准库 json：JSON 解析与序列化
import logging  # 标准库 logging：日志记录
import re  # 标准库 re：正则表达式
from dataclasses import replace  # 标准库 dataclasses：数据类

import aiohttp  # 第三方 aiohttp：异步 HTTP 客户端/服务端
import av  # 第三方 PyAV：FFmpeg 音视频编解码
from aiohttp import web  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from aiortc import RTCIceServer, RTCRtpSender, RTCSessionDescription  # 第三方 aiortc：WebRTC 协议实现
from aiortc.sdp import SessionDescription  # 第三方 aiortc：WebRTC 协议实现
from yarl import URL  # 第三方 yarl：URL 解析与拼接

from ..providers.errors import ProviderError  # 项目内：统一异常 ProviderError
from ..renderer.protocol import SAMPLE_RATE  # 项目内：渲染协议常量/采样率
from ..rtc.codec_policy import configure_audio_senders  # 项目内：配置音频发送器编码策略
from ..rtc.connection import WebRTCConnection  # 项目内：WebRTC 连接封装
from ..rtc.extended_media import ExtendedMedia, RepairOptions  # 项目内：扩展媒体（RED/FEC/TWCC）
from ..rtc.opus_receive import configure_audio_receivers  # 项目内：Opus 接收与 FEC
from ..rtc.uplink_loss import UplinkLoss, configure_uplink_loss  # 项目内：上行丢包注入（弱网模拟）
from ..rtc.video_resilience import configure_video_resilience  # 项目内：视频反馈（NACK/PLI/FIR/REMB）
from ..session.session_manager import SessionLimitReached  # 项目内：会话管理器 SessionManager


class WebRTCAPI:
    # 保存应用注入的配置、会话表、模型字典、头像 API 与媒体轨工厂函数
    def __init__(self, settings, sessions, tts_providers, capture_writers, avatar_api, track_factory):
        self.settings = settings
        self.sessions = sessions
        self.tts_providers = tts_providers
        self.capture_writers = capture_writers
        self.avatar_api = avatar_api
        self.track_factory = track_factory

    # 校验 SDP 与扩展参数，创建受并发数限制的连接并完成媒体策略安装和 Answer
    # 处理浏览器 POST /api/rtc 的 SDP Offer，并返回 Studio 对端的 SDP Answer
    async def offer(self, request):
        body = await request.json()
        # 校验 JSON 为字典，Offer 类型与 SDP 字符串必须正确；不符合则直接返回400
        if not isinstance(body, dict) or body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
            raise web.HTTPBadRequest(text="SDP offer 无效")
        mode = body.get("mode", "conversation")
        if mode not in ("conversation", "direct"):
            raise web.HTTPBadRequest(text="会话模式无效")
        # direct 与 conversation 分别为原声直驱与自动长连接对话；旧客户端可传 auto=true
        direct = mode == "direct"
        # 使用 is not True 严格判断布尔值，已移除的手动录音请求返回400
        if not direct and "auto" in body and body["auto"] is not True:
            raise web.HTTPBadRequest(text="手动录音已移除，请使用自动对话")
        if direct and not self.settings.direct_render_url:
            raise web.HTTPServiceUnavailable(text="原声直驱未配置")
        # 直驱不合成语音，但仍需共享 HTTP 客户端；对话按所选语音引擎取得独立配置
        engine = "melo" if direct else body.get("tts_engine", "melo")
        if not isinstance(engine, str) or engine not in self.tts_providers:
            raise web.HTTPBadRequest(text="语音引擎不可用")
        providers = self.tts_providers[engine]
        session_settings = providers.settings
        # 头像 ID 为32位小写十六进制字符串，它将作为 Renderer 查询参数，而非任意文件路径
        avatar = body.get("avatar", "")
        if not isinstance(avatar, str) or (avatar and not re.fullmatch(r"[0-9a-f]{32}", avatar)):
            raise web.HTTPBadRequest(text="头像标识无效")
        # 轨道回调会在 setRemoteDescription 内启动采集，需提前确定是否启用渲染。
        try:
            media = SessionDescription.parse(body["sdp"]).media
        except (ValueError, IndexError, AssertionError) as error:
            raise web.HTTPBadRequest(text="SDP offer 无效") from error
        # 集合推导式只收集实际启用且端口非零的媒体类型；纯音频对话允许没有视频
        kinds = {m.kind for m in media if m.port and m.direction != "inactive"}
        has_video = "video" in kinds
        if "audio" not in kinds:
            raise web.HTTPBadRequest(text="需要音频轨")
        if not has_video and (direct or avatar):
            raise web.HTTPBadRequest(text="直驱或指定头像需要视频轨")
        if avatar:
            if not self.settings.direct_render_url or not (direct or self.settings.render_reply_streaming):
                raise web.HTTPBadRequest(text="当前模式不支持选择头像")
            # 先验证 Renderer 头像目录中确实存在该 ID，防止请求不存在的角色资源
            result = await self.avatar_api.request_avatars()
            if result.status != 200:
                return result
            catalog = json.loads(result.text)
            if not isinstance(catalog, dict) or not isinstance(catalog.get("avatars"), list):
                raise web.HTTPBadGateway(text="Renderer 返回了无效的头像列表")
            if not any(isinstance(item, dict) and item.get("id") == avatar for item in catalog["avatars"]):
                raise web.HTTPBadRequest(text="头像不存在，请刷新头像列表")
            # Settings 不可变，用 replace 复制当前会话配置并增加 avatar 查询参数，不影响其他会话
            session_settings = replace(
                session_settings,
                direct_render_url=str(URL(self.settings.direct_render_url).update_query(avatar=avatar)),
            )
        # 解析可选弱网模拟及纠错参数，将输入校验错误转换成 HTTP 400
        try:
            uplink_loss = UplinkLoss.parse(body.get("uplink_loss"))
            repair_options = RepairOptions.parse(body.get("rtp_repair"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        # **item 将字典的键值拆成 RTCIceServer 的关键字参数，构造 aiortc 接受的 ICE 配置
        ice = [RTCIceServer(**item) for item in self.settings.ice_servers("server", server=True)]
        try:
            # lambda 是无参连接工厂，SessionManager 会在容量检查通过后才实际创建连接；租期为3600秒
            session = self.sessions.create(
                lambda: WebRTCConnection(ice),
                providers,
                session_settings,
                direct=direct,
                video=has_video,
                lease_seconds=3600,
            )
        except SessionLimitReached:
            raise web.HTTPServiceUnavailable(text="并发会话已满") from None
        # 取得会话中 aiortc 的 RTCPeerConnection 对象，后续协商及媒体策略操作都基于它
        pc = session.connection.pc
        rtc = None

        # 仅将浏览器的音频轨接入录音流程，其他类型不作为语音输入
        # 事件装饰器注册同步 track 回调；收到远端音轨时 attach 会创建后台采集与识别任务
        @pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                session.attach(track)

        # 连接失败或关闭时移除会话，取消租期任务并释放资源
        # 连接状态变化是异步事件处理函数；失败或关闭走共享清理入口
        @pc.on("connectionstatechange")
        async def on_connection():
            if pc.connectionState in ("failed", "closed") and not session.closed:
                await self.sessions.close(session.id)

        try:
            # 仅显式开启诊断时创建 RTC 记录器；保留原始 Offer SDP 以便分析协商问题
            if self.settings.rtc_diagnostics:
                rtc = session.connection.watch(self.settings.data_dir, session.id)
                if rtc:
                    self.capture_writers[session.id] = rtc
                    rtc.event("offer.received", type=body["type"])
                    rtc.sdp("offer", body["sdp"])
            # 读取本端可用的视频编解码器，按 H264、VP8、RTX 的顺序构建优先列表
            codecs = RTCRtpSender.getCapabilities("video").codecs
            preferred = [codec for name in ("H264", "VP8", "rtx") for codec in codecs if codec.name == name]
            if direct:
                # aiortc 在解析 Offer 时决定发包顺序，直驱在协商前设置优先级。
                video = pc.addTransceiver("video", direction="sendonly")
                video.setCodecPreferences(preferred)
            if rtc:
                rtc.event("setRemoteDescription.start")
            # 设置浏览器提供的远端描述，aiortc 在这一步解析媒体协商并触发接收轨回调
            await pc.setRemoteDescription(RTCSessionDescription(body["sdp"], body["type"]))
            if rtc:
                rtc.event("setRemoteDescription.success")
            # 对自选头像构造 Renderer 的待机图片 HTTP 地址，保留原查询参数
            idle_url = None
            if avatar:
                stream_url = URL(session_settings.direct_render_url)
                scheme = "https" if stream_url.scheme == "wss" else "http"
                idle_url = stream_url.with_scheme(scheme).with_name("idle").with_query(stream_url.query)
                if not direct:
                    idle_url = idle_url.update_query(reply="1")
            # 满足视频待机条件时预取原始画面；预取失败记录日志但不阻断通话
            if idle_url or (
                has_video and not direct and self.settings.demo_mode_picker and self.settings.render_url
            ):
                try:
                    session.idle_video = await providers.renderer.idle_video(idle_url)
                except (aiohttp.ClientError, TimeoutError, av.FFmpegError, ProviderError) as error:
                    # 说明：待机头像不可用，记录日志后继续（%s 为错误对象）
                    logging.getLogger(__name__).warning("Idle avatar unavailable: %s", error)
            # 流式 Renderer/直驱使用16kHz PCM，普通 TTS 路径采用当前合成引擎采样率
            audio_rate = SAMPLE_RATE if direct or session.reply_stream else session.settings.tts_sample_rate
            gain = 1.26 if self.settings.demo_mode_picker else 1.0
            if self.settings.demo_mode_picker and not direct and engine == "melo":
                # 补偿 MeloTTS 约 12 dB 的电平差，峰值仍由音轨限制。
                gain *= 4.0
            # 添加本端送给浏览器播放的音频轨及可选视频轨，轨道从 Session 拉取帧
            pc.addTrack(self.track_factory(session, "audio", audio_rate, gain=gain))
            if has_video:
                pc.addTrack(self.track_factory(session, "video"))
                if not direct:
                    video = next(item for item in pc.getTransceivers() if item.kind == "video")
                    video.setCodecPreferences(preferred)
            # 在协商 Answer 前后安装音频编码、解码、丢包模拟、FEC/RTX 等连接级 RTP 策略
            configure_audio_senders(pc, body["sdp"], self.settings, session.id, rtc)
            # 直驱即使未开启 FEC，也能跳过填充序号并保留紧接着的原声。
            configure_audio_receivers(pc, self.settings, rtc, reorder_opus=direct,
                                      low_latency=bool(session.direct_stream and session.direct_stream.raw_frames))
            if has_video:
                configure_video_resilience(pc, body["sdp"], rtc)
            extended = ExtendedMedia(pc, body["sdp"], repair_options, rtc)
            configure_uplink_loss(pc, uplink_loss, rtc)
            extended.install_receive()
            if rtc:
                rtc.attach(pc)
            extended.install_send()
            # 先由 aiortc 生成 Answer，再按实际支持的媒体扩展修正其 SDP
            answer = extended.answer(await pc.createAnswer())
            if rtc:
                rtc.event("answer.created")
                rtc.event("setLocalDescription.start")
            # 限制本地描述及 ICE 协商的等待时间，防止无响应客户端一直占用会话容量
            async with asyncio.timeout(20):
                await pc.setLocalDescription(answer)
            if rtc:
                rtc.sdp("answer", pc.localDescription.sdp)
                rtc.event("setLocalDescription.success")
                rtc.event("answer.response_prepared")
        # BaseException 同时包含任务取消；协商失败必须先释放已经创建的 Session，再重新抛异常
        except BaseException as error:
            if rtc:
                rtc.event("negotiation.error", error=type(error).__name__, detail=str(error))
            await self.sessions.close(session.id)
            raise
        # 把本地 SDP Answer 与会话 ID 返回浏览器，浏览器据此 setRemoteDescription；媒体本身走 RTP 而非这个 JSON
        return web.json_response(
            {
                "session": session.id,
                "type": "answer",
                "sdp": pc.localDescription.sdp,
                "tts_engine": None if direct else engine,
            }
        )
