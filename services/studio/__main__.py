import asyncio
import json
import logging
import os
import re
from pathlib import Path

import aiohttp
from aiohttp import web
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCRtpSender, RTCSessionDescription

from .config import Settings
from .media import StudioTrack
from .providers import Providers
from .session import Session

STATIC = Path(__file__).parent / "web"


def create_app(settings):
    """绑定网页、WebRTC 信令和诊断接口，管理活动会话。"""
    sessions = {}

    @web.middleware
    async def protect(request, handler):
        if request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            local = {f"http://localhost:{settings.port}", f"http://127.0.0.1:{settings.port}"}
            if origin and origin not in (local | {settings.origin}):
                raise web.HTTPForbidden(text="Origin 不匹配")
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        return await handler(request)

    application = web.Application(middlewares=[protect], client_max_size=128 * 1024)

    async def lifespan(app):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        # 所有会话共用 HTTP 连接池，退出时先关闭会话，再关闭连接池。
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as http:
            app["providers"] = Providers(http, settings)
            yield
            await asyncio.gather(*(session.close() for session in list(sessions.values())),
                                 return_exceptions=True)

    def find(request):
        identifier = request.match_info["session"]
        try:
            return sessions[identifier]
        except KeyError:
            raise web.HTTPNotFound(text="会话已结束") from None

    async def offer(request):
        body = await request.json()
        if not isinstance(body, dict) or body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
            raise web.HTTPBadRequest(text="SDP offer 无效")
        if len(sessions) >= 4:
            raise web.HTTPServiceUnavailable(text="并发会话已满")
        ice = [RTCIceServer(**item) for item in settings.ice_servers("server", server=True)]
        pc = RTCPeerConnection(RTCConfiguration(iceServers=ice))
        session = Session(pc, request.app["providers"], settings, auto=body.get("auto") is True)
        sessions[session.id] = session

        async def expire():
            # 浏览器未主动断开时，租期到达后也会回收会话。
            await asyncio.sleep(3600)
            current = sessions.pop(session.id, None)
            if current:
                await current.close()

        lease = asyncio.create_task(expire())

        @pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                session.attach(track)

        @pc.on("connectionstatechange")
        async def on_connection():
            if pc.connectionState in ("failed", "closed"):
                current = sessions.pop(session.id, None)
                if current:
                    if lease is not asyncio.current_task():
                        lease.cancel()
                    await current.close()

        try:
            await pc.setRemoteDescription(RTCSessionDescription(body["sdp"], body["type"]))
            offered = {item.kind for item in pc.getTransceivers()}
            if not {"audio", "video"} <= offered:
                raise web.HTTPBadRequest(text="需要音频和视频轨")
            pc.addTrack(StudioTrack(session, "audio", settings.tts_sample_rate))
            pc.addTrack(StudioTrack(session, "video"))
            codecs = RTCRtpSender.getCapabilities("video").codecs
            video = next(item for item in pc.getTransceivers() if item.kind == "video")
            video.setCodecPreferences([codec for name in ("H264", "VP8", "rtx")
                                       for codec in codecs if codec.name == name])
            async with asyncio.timeout(20):
                await pc.setLocalDescription(await pc.createAnswer())
        except BaseException:
            sessions.pop(session.id, None)
            lease.cancel()
            await session.close()
            raise
        return web.json_response({"session": session.id, "type": "answer",
                                  "sdp": pc.localDescription.sdp})

    async def start(request):
        try:
            return web.json_response(find(request).begin())
        except ValueError as error:
            raise web.HTTPConflict(text=str(error)) from None

    async def stop(request):
        session = find(request)
        if not session.turn:
            raise web.HTTPConflict(text="当前没有录音")
        session.turn.end()
        return web.json_response(session.turn.trace.snapshot())

    async def trace(request):
        session = find(request)
        turn = session.turn
        view = turn.trace.snapshot(live=True) if turn else {}
        return web.json_response({**view, "auto": session.auto, "busy": session.busy,
                                  "capture_ended": session.capture_ended, "saved_turn": session.last_saved_turn})

    # 已落盘的诊断在 WebRTC 会话结束后仍可下载。
    def diagnostic_directory(request):
        identifier = request.match_info["session"]
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            raise web.HTTPNotFound()
        return settings.data_dir / identifier

    async def turn_list(request):
        directory = diagnostic_directory(request)

        def read():
            paths = sorted(directory.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
            turns = []
            for path in paths[:30]:
                record = json.loads(path.read_text(encoding="utf-8"))
                turns.append({key: record.get(key) for key in ("turn", "status", "started_utc_ms")})
            return turns

        return web.json_response(await asyncio.to_thread(read))

    async def export_turn(request):
        directory = diagnostic_directory(request)
        turn = request.match_info["turn"]
        if not re.fullmatch("[0-9a-f]{32}", turn):
            raise web.HTTPNotFound()
        path = directory / (turn + ".json")
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{turn}.json"'})

    async def close(request):
        session = sessions.get(request.match_info["session"])
        if session:
            await session.close()
        return web.json_response({"closed": True})

    async def ice(_):
        ice_config = {"iceServers": settings.ice_servers("browser")}
        if settings.browser_ice_relay_only:
            ice_config["iceTransportPolicy"] = "relay"
        return web.json_response(ice_config)

    async def health(_):
        return web.json_response({"ready": True})

    async def index(_):
        return web.FileResponse(STATIC / "index.html")

    async def client(_):
        return web.FileResponse(STATIC / "client.js")

    application.cleanup_ctx.append(lifespan)
    application.add_routes([
        web.get("/", index), web.get("/client.js", client), web.get("/healthz", health),
        web.get("/api/ice", ice), web.post("/api/rtc", offer),
        web.post("/api/sessions/{session}/start", start),
        web.post("/api/sessions/{session}/stop", stop),
        web.get("/api/sessions/{session}/trace", trace),
        web.get("/api/sessions/{session}/turns", turn_list),
        web.get("/api/sessions/{session}/turns/{turn}", export_turn),
        web.delete("/api/sessions/{session}", close),
    ])
    return application


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    config = Settings.load()
    web.run_app(create_app(config), host=os.getenv("STUDIO_BIND_HOST", "127.0.0.1"),
                port=config.port)
