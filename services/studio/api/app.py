# Studio 的 HTTP 与 WebRTC 入口，负责创建、查询及回收会话
# 先协商原生编解码器，再安装实例级媒体修复与诊断包装；诊断下载仅打包允许的文件
import asyncio
import json
import logging
import os
import re
import tempfile
import zipfile
import weakref
from dataclasses import replace
from pathlib import Path

import aiohttp
import av
from aiohttp import web
from aiortc import RTCIceServer, RTCRtpSender, RTCSessionDescription
from aiortc.sdp import SessionDescription
from yarl import URL

from ..config import AVATAR_UPLOAD_MAX, Settings
from ..renderer.direct import RATE
from ..rtc.connection import WebRTCConnection
from ..rtc.codec_policy import configure_audio_senders
from ..rtc.opus_receive import configure_audio_receivers
from ..rtc.uplink_loss import UplinkLoss, configure_uplink_loss
from ..rtc.video_resilience import configure_video_resilience
from ..rtc.extended_media import ExtendedMedia, RepairOptions
from ..media.tracks import StudioTrack
from ..providers.client import ProviderError, Providers
from ..session.manager import SessionLimitReached, SessionManager

STATIC = Path(__file__).parents[1] / "web"


def create_app(settings):
    """绑定网页、WebRTC 信令和诊断接口，管理活动会话。"""
    sessions = SessionManager(settings.max_sessions)
    capture_writers = weakref.WeakValueDictionary()
    tts_providers = {}
    avatar_upload_lock = asyncio.Lock()
    tts_settings = {"melo": settings}
    if settings.tts_moss_url:
        tts_settings["moss"] = replace(settings, tts_url=settings.tts_moss_url,
                                       tts_sample_rate=22050, tts_speaker="ZH")
    if settings.tts_kokoro_url:
        tts_settings["kokoro"] = replace(settings, tts_url=settings.tts_kokoro_url,
                                         tts_sample_rate=22050, tts_speaker="ZH", tts_max_audio_seconds=60)

    # 校验 API 请求的 Origin，并将 API 响应标记为禁止缓存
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

    # 在应用生命周期内共享 HTTP 连接池，退出时先回收活动会话
    async def lifespan(app):
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        # 所有会话共用 HTTP 连接池，退出时先关闭会话，再关闭连接池。
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as http:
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

    async def renderer_avatars(method="GET", *, data=None, content_type=None):
        if not settings.direct_render_url:
            raise web.HTTPNotFound(text="头像库未启用")
        source = URL(settings.direct_render_url)
        url = source.with_scheme("https" if source.scheme == "wss" else "http").with_name("avatars")
        headers = {"Content-Type": content_type} if content_type else None
        timeout = aiohttp.ClientTimeout(total=330 if method == "POST" else 3)
        try:
            async with tts_providers["melo"].http.request(method, url, data=data, headers=headers,
                                                        timeout=timeout, allow_redirects=False) as response:
                if response.status >= 400:
                    if response.status in (400, 404, 409, 413, 415, 503):
                        return web.Response(status=response.status, text=await response.text())
                    raise web.HTTPBadGateway(text="Renderer 头像库暂时不可用")
                return web.json_response(await response.json(), status=response.status)
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            raise web.HTTPBadGateway(text="Renderer 头像库暂时不可用") from error

    async def avatars(_):
        return await renderer_avatars()

    async def upload_avatar(request):
        if not settings.direct_render_url:
            raise web.HTTPNotFound(text="头像库未启用")
        if request.content_type != "multipart/form-data":
            raise web.HTTPUnsupportedMediaType(text="请使用文件上传表单")
        if request.content_length is None:
            raise web.HTTPLengthRequired()
        if request.content_length >= AVATAR_UPLOAD_MAX:
            raise web.HTTPRequestEntityTooLarge(max_size=AVATAR_UPLOAD_MAX, actual_size=request.content_length,
                                               text="素材需小于 32 MB")
        if avatar_upload_lock.locked():
            raise web.HTTPConflict(text="正在制作另一个头像，请稍后重试")
        async with avatar_upload_lock:
            data = await request.clone(client_max_size=AVATAR_UPLOAD_MAX).read()
            return await renderer_avatars("POST", data=data, content_type=request.headers["Content-Type"])

    # 校验 SDP 与扩展参数，创建受并发数限制的连接并完成媒体策略安装和 Answer
    async def offer(request):
        body = await request.json()
        if not isinstance(body, dict) or body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
            raise web.HTTPBadRequest(text="SDP offer 无效")
        mode = body.get("mode", "conversation")
        if mode not in ("conversation", "direct"):
            raise web.HTTPBadRequest(text="会话模式无效")
        direct = mode == "direct"
        if direct and not settings.direct_render_url:
            raise web.HTTPServiceUnavailable(text="原声直驱未配置")
        engine = "melo" if direct else body.get("tts_engine", "melo")
        if not isinstance(engine, str) or engine not in tts_providers:
            raise web.HTTPBadRequest(text="语音引擎不可用")
        providers = tts_providers[engine]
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
            if not settings.direct_render_url or not (direct or settings.render_reply_streaming):
                raise web.HTTPBadRequest(text="当前模式不支持选择头像")
            result = await renderer_avatars()
            if result.status != 200:
                return result
            catalog = json.loads(result.text)
            if not isinstance(catalog, dict) or not isinstance(catalog.get("avatars"), list):
                raise web.HTTPBadGateway(text="Renderer 返回了无效的头像列表")
            if not any(isinstance(item, dict) and item.get("id") == avatar for item in catalog["avatars"]):
                raise web.HTTPBadRequest(text="头像不存在，请刷新头像列表")
            session_settings = replace(session_settings,
                                       direct_render_url=str(URL(settings.direct_render_url).update_query(avatar=avatar)))
        try:
            uplink_loss = UplinkLoss.parse(body.get("uplink_loss"))
            repair_options = RepairOptions.parse(body.get("rtp_repair"))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        ice = [RTCIceServer(**item) for item in settings.ice_servers("server", server=True)]
        try:
            session = sessions.create(lambda: WebRTCConnection(ice), providers, session_settings,
                                      auto=body.get("auto") is True, direct=direct, video=has_video,
                                      lease_seconds=3600)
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
                await sessions.close(session.id)

        try:
            if settings.rtc_diagnostics:
                rtc = session.connection.watch(settings.data_dir, session.id)
                if rtc:
                    capture_writers[session.id] = rtc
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
            if idle_url or (has_video and not direct and settings.demo_mode_picker and settings.render_url):
                try:
                    session.idle_video = await providers.idle_video(idle_url)
                except (aiohttp.ClientError, TimeoutError, av.FFmpegError, ProviderError) as error:
                    logging.getLogger(__name__).warning("Idle avatar unavailable: %s", error)
            audio_rate = RATE if direct or session.reply_stream else session.settings.tts_sample_rate
            gain = 1.26 if settings.demo_mode_picker else 1.0
            if settings.demo_mode_picker and not direct and engine == "melo":
                # 补偿 MeloTTS 约 12 dB 的电平差，峰值仍由音轨限制。
                gain *= 4.0
            pc.addTrack(StudioTrack(session, "audio", audio_rate, gain=gain))
            if has_video:
                pc.addTrack(StudioTrack(session, "video"))
                if not direct:
                    video = next(item for item in pc.getTransceivers() if item.kind == "video")
                    video.setCodecPreferences(preferred)
            configure_audio_senders(pc, body["sdp"], settings, session.id, rtc)
            # 直驱即使未开启 FEC，也能跳过填充序号并保留紧接着的原声。
            configure_audio_receivers(pc, settings, rtc, reorder_opus=direct)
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
            await sessions.close(session.id)
            raise
        return web.json_response({"session": session.id, "type": "answer",
                                  "sdp": pc.localDescription.sdp, "tts_engine": None if direct else engine})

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

    # 返回当前轮次快照与会话状态，供前端轮询处理进度
    async def trace(request):
        session = find(request)
        if session.direct is not None:
            stream = session.direct
            return web.json_response({"mode": "direct", "state": stream.state, "pairs": stream.received,
                                      "buffered_pairs": len(stream.pairs), "dropped_pairs": stream.dropped,
                                      "held_video_frames": stream.held_video_frames,
                                      "longest_video_hold": stream.longest_video_hold,
                                      "late_video_frames": stream.late_video_frames,
                                      "idle_input_pairs": stream.idle_input_pairs,
                                      "input_ready": stream.live_input_pairs >= 3})
        turn = session.turn
        view = turn.trace.snapshot(live=True) if turn else {}
        if session.echo is not None:
            view["echo_suppressed_frames"] = session.echo.suppressed_frames
        return web.json_response({**view, "auto": session.auto, "busy": session.busy,
                                  "capture_ended": session.capture_ended, "saved_turn": session.last_saved_turn})

    # 已落盘的诊断在 WebRTC 会话结束后仍可下载。
    # 只接受固定长度的十六进制会话 ID，再构造诊断目录路径
    def diagnostic_directory(request):
        identifier = request.match_info["session"]
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            raise web.HTTPNotFound()
        return settings.data_dir / identifier

    # 在线程中读取最近保存的轮次摘要，避免文件操作阻塞事件循环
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

    # 校验轮次标识并以附件返回已保存的单轮诊断 JSON
    async def export_turn(request):
        directory = diagnostic_directory(request)
        turn = request.match_info["turn"]
        if not re.fullmatch("[0-9a-f]{32}", turn):
            raise web.HTTPNotFound()
        path = directory / (turn + ".json")
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{turn}.json"'})

    # 以白名单收集 RTC 文件及合法轮次 JSON，跳过符号链接
    def session_files(directory):
        files = []
        for name in ("media.pcapng", "offer.sdp", "answer.sdp", "signaling.jsonl", "manifest.json"):
            path = directory / "rtc" / name
            if path.is_file() and not path.is_symlink():
                files.append((path, "rtc/" + name))
        for path in sorted(directory.glob("*.json")):
            if re.fullmatch("[0-9a-f]{32}", path.stem) and path.is_file() and not path.is_symlink():
                files.append((path, "turns/" + path.name))
        return files

    # 区分连接活跃、后台写入未完成和可下载状态
    async def capture_status(request):
        directory = diagnostic_directory(request)
        active = request.match_info["session"] in sessions
        writer = capture_writers.get(request.match_info["session"])
        pending = bool(writer and writer.thread.is_alive())
        files = await asyncio.to_thread(session_files, directory)
        return web.json_response({"active": active, "pending": pending,
                                  "available": bool(files) and not active and not pending,
                                  "capture": any(name == "rtc/media.pcapng" for _, name in files)})

    # 确认会话与写入线程均已结束后，在线程中打包并分块发送诊断 ZIP
    async def export_session(request):
        directory = diagnostic_directory(request)
        identifier = request.match_info["session"]
        writer = capture_writers.get(identifier)
        if identifier in sessions or (writer and writer.thread.is_alive()):
            raise web.HTTPConflict(text="请先断开会话，等待诊断保存完成后下载")

        # 将白名单内的文件写入临时 ZIP，失败时立即关闭临时文件
        def pack():
            files = session_files(directory)
            if not files:
                raise web.HTTPNotFound(text="该会话暂无已保存的诊断文件")
            archive = tempfile.TemporaryFile()
            try:
                with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                    for path, name in files:
                        bundle.write(path, name)
                length = archive.tell()
                archive.seek(0)
                return archive, length
            except BaseException:
                archive.close()
                raise

        # Shield packing so cancellation cannot leak the temporary file returned by the worker
        packing = asyncio.create_task(asyncio.to_thread(pack))
        try:
            archive, length = await asyncio.shield(packing)
        except asyncio.CancelledError:
            # 打包等待被取消时，回收后台任务随后返回的临时归档文件
            def cleanup(task):
                if not task.cancelled() and task.exception() is None:
                    task.result()[0].close()
            packing.add_done_callback(cleanup)
            raise
        try:
            response = web.StreamResponse(headers={
                "Content-Type": "application/zip", "Content-Length": str(length),
                "Content-Disposition": f'attachment; filename="studio-{identifier}.zip"',
                "Cache-Control": "no-store",
            })
            await response.prepare(request)
            while chunk := await asyncio.to_thread(archive.read, 256 * 1024):
                await response.write(chunk)
            await response.write_eof()
            return response
        finally:
            archive.close()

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
        return web.json_response({"mode_picker": bool(settings.demo_mode_picker and settings.direct_render_url
                                                      and (settings.render_reply_streaming or settings.render_url)),
                                  "avatar_renderer": bool(settings.direct_render_url),
                                  "avatar_reply": bool(settings.direct_render_url and settings.render_reply_streaming),
                                  "tts_engines": list(tts_settings)})

    # 返回当前 HTTP 服务的就绪信息，供容器健康检查使用
    async def health(_):
        return web.json_response({"ready": True})

    # 返回静态页面文件，由浏览器加载交互界面
    async def index(_):
        return web.FileResponse(STATIC / "index.html")

    # 返回前端脚本文件，交互逻辑不内嵌到页面模板中
    async def client(_):
        return web.FileResponse(STATIC / "client.js")

    async def audio_sample(request):
        mode = request.match_info["mode"]
        return web.FileResponse(STATIC.parent / "assets" / f"demo-{mode}.mp3")

    application.cleanup_ctx.append(lifespan)
    application.add_routes([
        web.get("/", index), web.get("/client.js", client), web.get("/healthz", health),
        web.get(r"/samples/{mode:direct|conversation}.mp3", audio_sample),
        web.get("/api/demo", demo),
        web.get("/api/avatars", avatars), web.post("/api/avatars", upload_avatar),
        web.get("/api/ice", ice), web.post("/api/rtc", offer),
        web.post("/api/sessions/{session}/start", start),
        web.post("/api/sessions/{session}/stop", stop),
        web.get("/api/sessions/{session}/trace", trace),
        web.get("/api/sessions/{session}/capture", capture_status),
        web.get("/api/sessions/{session}/capture.zip", export_session),
        web.get("/api/sessions/{session}/turns", turn_list),
        web.get("/api/sessions/{session}/turns/{turn}", export_turn),
        web.delete("/api/sessions/{session}", close),
    ])
    return application


def main():
    logging.basicConfig(level=logging.INFO)
    config = Settings.load()
    web.run_app(create_app(config), host=os.getenv("STUDIO_BIND_HOST", "127.0.0.1"),
                port=config.port)


if __name__ == "__main__":
    main()
