"""Studio 应用生命周期、通用接口和路由注册。"""

import logging
import weakref
from dataclasses import replace
from pathlib import Path

import aiohttp
from aiohttp import web

from ..config import Settings
from ..media.tracks import StudioTrack
from ..providers.model_clients import ModelClients
from ..session.session_manager import SessionManager
from .avatar import AvatarAPI
from .diagnostics import DiagnosticsAPI
from .webrtc import WebRTCAPI

STATIC = Path(__file__).parents[1] / "web"


def build_tts_settings(settings):
    tts_settings = {"melo": settings}
    if settings.tts_moss_url:
        tts_settings["moss"] = replace(
            settings,
            tts_url=settings.tts_moss_url,
            tts_sample_rate=22050,
            tts_speaker="ZH",
        )
    if settings.tts_kokoro_url:
        tts_settings["kokoro"] = replace(
            settings,
            tts_url=settings.tts_kokoro_url,
            tts_sample_rate=22050,
            tts_speaker="ZH",
            tts_max_audio_seconds=60,
        )
    return tts_settings


class StudioApp:
    """每个应用实例独立管理会话、模型客户端和诊断写入器。"""

    def __init__(self, settings):
        self.settings = settings
        self.sessions = SessionManager(settings.max_sessions)
        self.capture_writers = weakref.WeakValueDictionary()
        self.tts_settings = build_tts_settings(settings)
        self.tts_providers = {}

    # 校验 API 请求的 Origin，并将 API 响应标记为禁止缓存
    @web.middleware
    async def protect(self, request, handler):
        if request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            local = {
                f"http://localhost:{self.settings.port}",
                f"http://127.0.0.1:{self.settings.port}",
            }
            if origin and origin not in (local | {self.settings.origin}):
                raise web.HTTPForbidden(text="Origin 不匹配")
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        return await handler(request)

    # 在应用生命周期内共享 HTTP 连接池，退出时先回收活动会话
    async def lifespan(self, app):
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        # 所有会话共用 HTTP 连接池，退出时先关闭会话，再关闭连接池。
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as http_client:
            # 合成缓存按引擎隔离，同一句话也要使用所选音色合成。
            for engine, selected in self.tts_settings.items():
                self.tts_providers[engine] = ModelClients(http_client, selected)
            sip = None
            if self.settings.sip_port:
                from ..sip.signaling import SipEndpoint

                sip = SipEndpoint(self.settings, self.sessions, self.tts_providers["melo"])
                sip.start()
            try:
                yield
            finally:
                if sip:
                    sip.accepting = False
                await self.sessions.close_all()
                if sip:
                    await sip.stop()

    # 按路由中的会话标识查找对象，已回收的会话转换为 HTTP 404
    def get_session(self, request):
        identifier = request.match_info["session"]
        session = self.sessions.get(identifier)
        if session is None:
            raise web.HTTPNotFound(text="会话已结束")
        return session

    # 开始一轮手动录音，将不允许开始的状态转换为 HTTP 409
    async def start_recording(self, request):
        try:
            return web.json_response(self.get_session(request).begin())
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None

    async def stop_recording(self, request):
        session = self.get_session(request)
        if session.direct_stream is not None:
            raise web.HTTPConflict(text="原声直驱会话持续收音")
        if session.streaming_asr:
            raise web.HTTPConflict(text="自动识别会话由 FunASR 分轮")
        if not session.current_turn:
            raise web.HTTPConflict(text="当前没有录音")
        session.current_turn.end()
        return web.json_response(session.current_turn.trace.snapshot())

    async def close_session(self, request):
        await self.sessions.close(request.match_info["session"])
        return web.json_response({"closed": True})

    # 提供浏览器 ICE 配置，按运行开关决定是否仅允许中继候选
    async def ice(self, _):
        ice_config = {"iceServers": self.settings.ice_servers("browser")}
        if self.settings.browser_ice_relay_only:
            ice_config["iceTransportPolicy"] = "relay"
        return web.json_response(ice_config)

    async def demo(self, _):
        return web.json_response(
            {
                "mode_picker": bool(
                    self.settings.demo_mode_picker
                    and self.settings.direct_render_url
                    and (self.settings.render_reply_streaming or self.settings.render_url)
                ),
                "avatar_renderer": bool(self.settings.direct_render_url),
                "avatar_reply": bool(
                    self.settings.direct_render_url and self.settings.render_reply_streaming
                ),
                "tts_engines": list(self.tts_settings),
            }
        )

    # 返回当前 HTTP 服务的就绪信息，供容器健康检查使用
    async def health(self, _):
        return web.json_response({"ready": True})

    # 返回静态页面文件，由浏览器加载交互界面
    async def index(self, _):
        return web.FileResponse(STATIC / "index.html")

    async def audio_sample(self, request):
        mode = request.match_info["mode"]
        return web.FileResponse(STATIC.parent / "assets" / f"demo-{mode}.mp3")


def create_app(settings):
    studio = StudioApp(settings)
    application = web.Application(middlewares=[studio.protect], client_max_size=128 * 1024)
    application.cleanup_ctx.append(studio.lifespan)

    avatars = AvatarAPI(settings, studio.tts_providers)
    diagnostics = DiagnosticsAPI(settings, studio.sessions, studio.capture_writers, studio.get_session)
    webrtc = WebRTCAPI(
        settings, studio.sessions, studio.tts_providers, studio.capture_writers, avatars, StudioTrack
    )
    application.add_routes(
        [
            web.get("/", studio.index),
            web.static("/static", STATIC),
            web.get("/healthz", studio.health),
            web.get(r"/samples/{mode:direct|conversation}.mp3", studio.audio_sample),
            web.get("/api/demo", studio.demo),
            web.get("/api/avatars", avatars.list_avatars),
            web.post("/api/avatars", avatars.upload_avatar),
            web.get("/api/ice", studio.ice),
            web.post("/api/rtc", webrtc.offer),
            web.post("/api/sessions/{session}/start", studio.start_recording),
            web.post("/api/sessions/{session}/stop", studio.stop_recording),
            web.get("/api/sessions/{session}/trace", diagnostics.trace),
            web.get("/api/sessions/{session}/capture", diagnostics.capture_status),
            web.get("/api/sessions/{session}/capture.zip", diagnostics.export_session),
            web.get("/api/sessions/{session}/turns", diagnostics.turn_list),
            web.get("/api/sessions/{session}/turns/{turn}", diagnostics.export_turn),
            web.delete("/api/sessions/{session}", studio.close_session),
        ]
    )
    return application


def main():
    logging.basicConfig(level=logging.INFO)
    config = Settings.load()
    web.run_app(create_app(config), host=config.bind_host, port=config.port)
