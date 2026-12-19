"""SDP 协商、媒体轨注册和连接级策略。"""

import asyncio
import json
import logging
import re
from dataclasses import replace

import aiohttp
import av
from aiohttp import web
from aiortc import RTCIceServer, RTCRtpSender, RTCSessionDescription
from aiortc.sdp import SessionDescription
from yarl import URL

from ..providers.errors import ProviderError
from ..renderer.protocol import SAMPLE_RATE
from ..rtc.codec_policy import configure_audio_senders
from ..rtc.connection import WebRTCConnection
from ..rtc.extended_media import ExtendedMedia, RepairOptions
from ..rtc.opus_receive import configure_audio_receivers
from ..rtc.uplink_loss import UplinkLoss, configure_uplink_loss
from ..rtc.video_resilience import configure_video_resilience
from ..session.session_manager import SessionLimitReached


class WebRTCAPI:
    def __init__(self, settings, sessions, tts_providers, capture_writers, avatar_api, track_factory):
        self.settings = settings
        self.sessions = sessions
        self.tts_providers = tts_providers
        self.capture_writers = capture_writers
        self.avatar_api = avatar_api
        self.track_factory = track_factory

    # 校验 SDP 与扩展参数，创建受并发数限制的连接并完成媒体策略安装和 Answer
    async def offer(self, request):
        body = await request.json()
        if not isinstance(body, dict) or body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
            raise web.HTTPBadRequest(text="SDP offer 无效")
        mode = body.get("mode", "conversation")
        if mode not in ("conversation", "direct"):
            raise web.HTTPBadRequest(text="会话模式无效")
        direct = mode == "direct"
        if direct and not self.settings.direct_render_url:
            raise web.HTTPServiceUnavailable(text="原声直驱未配置")
        engine = "melo" if direct else body.get("tts_engine", "melo")
        if not isinstance(engine, str) or engine not in self.tts_providers:
            raise web.HTTPBadRequest(text="语音引擎不可用")
        providers = self.tts_providers[engine]
        session_settings = providers.settings
        avatar = body.get("avatar", "")
        if not isinstance(avatar, str) or (avatar and not re.fullmatch(r"[0-9a-f]{32}", avatar)):
            raise web.HTTPBadRequest(text="头像标识无效")
        # 轨道回调会在 setRemoteDescription 内启动采集，需提前确定是否启用渲染。
        try:
            media = SessionDescription.parse(body["sdp"]).media
        except (ValueError, IndexError, AssertionError) as error:
            raise web.HTTPBadRequest(text="SDP offer 无效") from error
        kinds = {m.kind for m in media if m.port and m.direction != "inactive"}
        has_video = "video" in kinds
        if "audio" not in kinds:
            raise web.HTTPBadRequest(text="需要音频轨")
        if not has_video and (direct or avatar):
            raise web.HTTPBadRequest(text="直驱或指定头像需要视频轨")
        if avatar:
            if not self.settings.direct_render_url or not (direct or self.settings.render_reply_streaming):
                raise web.HTTPBadRequest(text="当前模式不支持选择头像")
            result = await self.avatar_api.request_avatars()
            if result.status != 200:
                return result
            catalog = json.loads(result.text)
            if not isinstance(catalog, dict) or not isinstance(catalog.get("avatars"), list):
                raise web.HTTPBadGateway(text="Renderer 返回了无效的头像列表")
            if not any(isinstance(item, dict) and item.get("id") == avatar for item in catalog["avatars"]):
                raise web.HTTPBadRequest(text="头像不存在，请刷新头像列表")
            session_settings = replace(
                session_settings,
                direct_render_url=str(URL(self.settings.direct_render_url).update_query(avatar=avatar)),
            )
        try:
            uplink_loss = UplinkLoss.parse(body.get("uplink_loss"))
            repair_options = RepairOptions.parse(body.get("rtp_repair"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        ice = [RTCIceServer(**item) for item in self.settings.ice_servers("server", server=True)]
        try:
            session = self.sessions.create(
                lambda: WebRTCConnection(ice),
                providers,
                session_settings,
                auto=body.get("auto") is True,
                direct=direct,
                video=has_video,
                lease_seconds=3600,
            )
        except SessionLimitReached:
            raise web.HTTPServiceUnavailable(text="并发会话已满") from None
        pc = session.connection.pc
        rtc = None

        # 仅将浏览器的音频轨接入录音流程，其他类型不作为语音输入
        @pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                session.attach(track)

        # 连接失败或关闭时移除会话，取消租期任务并释放资源
        @pc.on("connectionstatechange")
        async def on_connection():
            if pc.connectionState in ("failed", "closed") and not session.closed:
                await self.sessions.close(session.id)

        try:
            if self.settings.rtc_diagnostics:
                rtc = session.connection.watch(self.settings.data_dir, session.id)
                if rtc:
                    self.capture_writers[session.id] = rtc
                    rtc.event("offer.received", type=body["type"])
                    rtc.sdp("offer", body["sdp"])
            codecs = RTCRtpSender.getCapabilities("video").codecs
            preferred = [codec for name in ("H264", "VP8", "rtx") for codec in codecs if codec.name == name]
            if direct:
                # aiortc 在解析 Offer 时决定发包顺序，直驱在协商前设置优先级。
                video = pc.addTransceiver("video", direction="sendonly")
                video.setCodecPreferences(preferred)
            if rtc:
                rtc.event("setRemoteDescription.start")
            await pc.setRemoteDescription(RTCSessionDescription(body["sdp"], body["type"]))
            if rtc:
                rtc.event("setRemoteDescription.success")
            idle_url = None
            if avatar:
                stream_url = URL(session_settings.direct_render_url)
                scheme = "https" if stream_url.scheme == "wss" else "http"
                idle_url = stream_url.with_scheme(scheme).with_name("idle").with_query(stream_url.query)
                if not direct:
                    idle_url = idle_url.update_query(reply="1")
            if idle_url or (
                has_video and not direct and self.settings.demo_mode_picker and self.settings.render_url
            ):
                try:
                    session.idle_video = await providers.renderer.idle_video(idle_url)
                except (aiohttp.ClientError, TimeoutError, av.FFmpegError, ProviderError) as error:
                    logging.getLogger(__name__).warning("Idle avatar unavailable: %s", error)
            audio_rate = SAMPLE_RATE if direct or session.reply_stream else session.settings.tts_sample_rate
            gain = 1.26 if self.settings.demo_mode_picker else 1.0
            if self.settings.demo_mode_picker and not direct and engine == "melo":
                # 补偿 MeloTTS 约 12 dB 的电平差，峰值仍由音轨限制。
                gain *= 4.0
            pc.addTrack(self.track_factory(session, "audio", audio_rate, gain=gain))
            if has_video:
                pc.addTrack(self.track_factory(session, "video"))
                if not direct:
                    video = next(item for item in pc.getTransceivers() if item.kind == "video")
                    video.setCodecPreferences(preferred)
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
            answer = extended.answer(await pc.createAnswer())
            if rtc:
                rtc.event("answer.created")
                rtc.event("setLocalDescription.start")
            async with asyncio.timeout(20):
                await pc.setLocalDescription(answer)
            if rtc:
                rtc.sdp("answer", pc.localDescription.sdp)
                rtc.event("setLocalDescription.success")
                rtc.event("answer.response_prepared")
        except BaseException as error:
            if rtc:
                rtc.event("negotiation.error", error=type(error).__name__, detail=str(error))
            await self.sessions.close(session.id)
            raise
        return web.json_response(
            {
                "session": session.id,
                "type": "answer",
                "sdp": pc.localDescription.sdp,
                "tts_engine": None if direct else engine,
            }
        )
