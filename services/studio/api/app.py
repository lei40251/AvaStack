"""Studio 应用生命周期、通用接口和路由注册。"""

import asyncio
import logging
import weakref
from dataclasses import replace
from pathlib import Path

import aiohttp
from aiohttp import web

from ..config import Settings
from ..media.tracks import StudioTrack
from ..providers.client import Providers
from ..session.manager import SessionManager
from .avatar import avatar_handlers
from .diagnostics import diagnostic_handlers
from .webrtc import offer_handler

STATIC = Path(__file__).parents[1] / "web"


def create_app(settings):
    """绑定网页、WebRTC 信令和诊断接口，管理活动会话。"""
    sessions = SessionManager(settings.max_sessions)
    capture_writers = weakref.WeakValueDictionary()
    tts_providers = {}
    avatar_upload_lock = asyncio.Lock()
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

    # 校验 API 请求的 Origin，并将 API 响应标记为禁止缓存
    @web.middleware
    async def protect(request, handler):
        if request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            local = {
                f"http://localhost:{settings.port}",
                f"http://127.0.0.1:{settings.port}",
            }
            if origin and origin not in (local | {settings.origin}):
                raise web.HTTPForbidden(text="Origin 不匹配")
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        return await handler(request)

    application = web.Application(middlewares=[protect], client_max_size=128 * 1024)

    # 在应用生命周期内共享 HTTP 连接池，退出时先回收活动会话
    async def lifespan(app):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        # 所有会话共用 HTTP 连接池，退出时先关闭会话，再关闭连接池。
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=75)
        ) as http:
            # 合成缓存按引擎隔离，同一句话也要使用所选音色合成。
            for engine, selected in tts_settings.items():
                tts_providers[engine] = Providers(http, selected)
            sip = None
            if settings.sip_port:
                from ..sip.signaling import SipEndpoint

                sip = SipEndpoint(settings, sessions, tts_providers["melo"])
                sip.start()
            try:
                yield
            finally:
                if sip:
                    sip.accepting = False
                await sessions.close_all()
                if sip:
                    await sip.stop()

    # 按路由中的会话标识查找对象，已回收的会话转换为 HTTP 404
    def find(request):
        identifier = request.match_info["session"]
        session = sessions.get(identifier)
        if session is None:
            raise web.HTTPNotFound(text="会话已结束")
        return session

    renderer_avatars, avatars, upload_avatar = avatar_handlers(
        settings, tts_providers, avatar_upload_lock
    )
    offer = offer_handler(
        settings,
        sessions,
        tts_providers,
        capture_writers,
        renderer_avatars,
        StudioTrack,
    )
    trace, turn_list, export_turn, capture_status, export_session = diagnostic_handlers(
        settings, sessions, capture_writers, find
    )

    # 开始一轮手动录音，将不允许开始的状态转换为 HTTP 409
    async def start(request):
        try:
            return web.json_response(find(request).begin())
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None

    async def stop(request):
        session = find(request)
        if session.direct is not None:
            raise web.HTTPConflict(text="原声直驱会话持续收音")
        if session.streaming_asr:
            raise web.HTTPConflict(text="自动识别会话由 FunASR 分轮")
        if not session.turn:
            raise web.HTTPConflict(text="当前没有录音")
        session.turn.end()
        return web.json_response(session.turn.trace.snapshot())

    async def close(request):
        await sessions.close(request.match_info["session"])
        return web.json_response({"closed": True})

    # 提供浏览器 ICE 配置，按运行开关决定是否仅允许中继候选
    async def ice(_):
        ice_config = {"iceServers": settings.ice_servers("browser")}
        if settings.browser_ice_relay_only:
            ice_config["iceTransportPolicy"] = "relay"
        return web.json_response(ice_config)

    async def demo(_):
        return web.json_response(
            {
                "mode_picker": bool(
                    settings.demo_mode_picker
                    and settings.direct_render_url
                    and (settings.render_reply_streaming or settings.render_url)
                ),
                "avatar_renderer": bool(settings.direct_render_url),
                "avatar_reply": bool(
                    settings.direct_render_url and settings.render_reply_streaming
                ),
                "tts_engines": list(tts_settings),
            }
        )

    # 返回当前 HTTP 服务的就绪信息，供容器健康检查使用
    async def health(_):
        return web.json_response({"ready": True})

    # 返回静态页面文件，由浏览器加载交互界面
    async def index(_):
        return web.FileResponse(STATIC / "index.html")

    async def audio_sample(request):
        mode = request.match_info["mode"]
        return web.FileResponse(STATIC.parent / "assets" / f"demo-{mode}.mp3")

    application.cleanup_ctx.append(lifespan)
    application.add_routes(
        [
            web.get("/", index),
            web.static("/static", STATIC),
            web.get("/healthz", health),
            web.get(r"/samples/{mode:direct|conversation}.mp3", audio_sample),
            web.get("/api/demo", demo),
            web.get("/api/avatars", avatars),
            web.post("/api/avatars", upload_avatar),
            web.get("/api/ice", ice),
            web.post("/api/rtc", offer),
            web.post("/api/sessions/{session}/start", start),
            web.post("/api/sessions/{session}/stop", stop),
            web.get("/api/sessions/{session}/trace", trace),
            web.get("/api/sessions/{session}/capture", capture_status),
            web.get("/api/sessions/{session}/capture.zip", export_session),
            web.get("/api/sessions/{session}/turns", turn_list),
            web.get("/api/sessions/{session}/turns/{turn}", export_turn),
            web.delete("/api/sessions/{session}", close),
        ]
    )
    return application


def main():
    logging.basicConfig(level=logging.INFO)
    config = Settings.load()
    web.run_app(create_app(config), host=config.bind_host, port=config.port)
