"""Studio 应用生命周期、通用接口和路由注册。

功能：创建 aiohttp 应用、注册路由与中间件，管理 HTTP 连接池、模型客户端、会话和 SIP 的生命周期。
上游：__main__.py（main() 启动）；浏览器 HTTP 请求经路由进入。
下游：api/webrtc.py、api/avatar.py、api/diagnostics.py、config.py、providers/model_clients.py、session/session_manager.py、media/tracks.py、sip/signaling.py。
"""

import asyncio
import os
from contextlib import AsyncExitStack
import logging  # 标准库 logging：日志记录
import weakref  # 标准库 weakref：弱引用
from dataclasses import replace  # 标准库 dataclasses：数据类
from pathlib import Path  # 标准库 pathlib：文件路径

import aiohttp  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from aiohttp import web  # 第三方 aiohttp：异步 HTTP 客户端/服务端

from ..config import Settings  # 项目内：运行配置 Settings
from ..media.tracks import StudioTrack  # 项目内：下行媒体轨 StudioTrack
from ..providers.model_clients import ModelClients  # 项目内：模型客户端集合 ModelClients
from ..session.session_manager import SessionManager  # 项目内：会话管理器 SessionManager
from .avatar import AvatarAPI  # 项目内：头像接口 AvatarAPI
from .diagnostics import DiagnosticsAPI  # 项目内：诊断接口 DiagnosticsAPI
from .webrtc import WebRTCAPI  # 项目内：WebRTC 接口 WebRTCAPI

# __file__ 是当前 Python 模块所在文件，parents[1] 对应 studio 包目录，拼接 web 得到静态资源路径
STATIC = Path(__file__).parents[1] / "web"


# 为每种已配置音色服务建立独立 Settings；dataclasses.replace 从不可变配置复制并覆盖指定字段
def build_tts_settings(settings):
    tts_settings = {"melo": settings}
    if settings.tts_moss_url:
        tts_settings["moss"] = replace(settings, tts_url=settings.tts_moss_url, tts_sample_rate=22050, tts_speaker="ZH")
    if settings.tts_kokoro_url:
        tts_settings["kokoro"] = replace(settings, tts_url=settings.tts_kokoro_url, tts_sample_rate=22050, tts_speaker="ZH", tts_max_audio_seconds=60)
    return tts_settings


class StudioApp:
    """每个应用实例独立管理会话、模型客户端和诊断写入器。"""

    # 每个应用保存共享资源；SessionManager 负责并发会话，弱引用字典在写入器不再被持有时自动移除
    def __init__(self, settings):
        self.settings = settings
        self.sessions = SessionManager(settings.max_sessions)
        self.capture_writers = weakref.WeakValueDictionary()
        self.tts_settings = build_tts_settings(settings)
        # 启动生命周期完成前该字典为空，之后存放各引擎对应的模型客户端
        self.tts_providers = {}

    # 校验 API 请求的 Origin，并将 API 响应标记为禁止缓存
    # 装饰器把 protect 注册为 aiohttp 中间件，每个 HTTP 请求先经过它，再调用真正的路由 handler
    @web.middleware
    async def protect(self, request, handler):
        if request.path.startswith("/api/"):
            # Origin 是网页发出请求的来源（协议、主机、端口）；允许两个本地地址及配置的外部来源
            origin = request.headers.get("Origin")
            local = {f"http://localhost:{self.settings.port}", f"http://127.0.0.1:{self.settings.port}"}
            # 集合 | 运算求并集，浏览器提供了不在白名单中的来源则返回403
            if origin and origin not in (local | {self.settings.origin}):
                raise web.HTTPForbidden(text="Origin 不匹配")
            # 等待实际业务处理返回，再加上禁止缓存响应头，避免页面看到旧诊断信息
            response = await handler(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        return await handler(request)

    # 在应用生命周期内共享 HTTP 连接池，退出时先回收活动会话
    # 这是一个含 yield 的异步生命周期生成器，aiohttp 在启动阶段执行到 yield，关闭时继续执行 finally
    async def lifespan(self, app):
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        # 所有会话共用 HTTP 连接池，退出时先关闭会话，再关闭连接池。
        # 共享 ClientSession 管理 HTTP 连接池；async with 确保所有模型连接最终被关闭
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as http_client,
                    AsyncExitStack() as resources):
            # 合成缓存按引擎隔离，同一句话也要使用所选音色合成。
            for engine, selected in self.tts_settings.items():
                self.tts_providers[engine] = ModelClients(http_client, selected)
            # SIP 是可选服务，端口配置为0时不导入 PJSUA2 绑定
            sip = None
            if self.settings.sip_port:
                from ..sip.signaling import SipEndpoint  # 项目内：SIP 信令端点 SipEndpoint

                sip = SipEndpoint(self.settings, self.sessions, self.tts_providers["melo"])
                await resources.enter_async_context(sip.running())
            # Windows 后台进程没有控制台信号，通过本次启动独有的文件请求正常退出。
            stop_file = os.getenv("STUDIO_DEMO_STOP_FILE")
            if stop_file:
                watcher = asyncio.create_task(_watch_stop(Path(stop_file)))
            # yield 将控制权交还给 HTTP 应用，应用此时正常服务请求
            try:
                yield
            finally:
                # 先拒绝新 SIP 呼叫，再关闭共享 SessionManager 中所有连接，最后停止信令端点
                if sip:
                    sip.accepting = False
                if stop_file:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
                await self.sessions.close_all()

    # 按路由中的会话标识查找对象，已回收的会话转换为 HTTP 404
    # match_info 从 URL 路由占位符取出 session ID；已失效或正在关闭的对象返回404
    def get_session(self, request):
        identifier = request.match_info["session"]
        session = self.sessions.get(identifier)
        if session is None:
            raise web.HTTPNotFound(text="会话已结束")
        return session

    # DELETE 会话请求进入共享关闭流程，重复请求仍返回已关闭状态
    async def close_session(self, request):
        await self.sessions.close(request.match_info["session"])
        return web.json_response({"closed": True})

    # 提供浏览器 ICE 配置，按运行开关决定是否仅允许中继候选
    # 将 TURN 地址与临时认证信息交给浏览器，用于 WebRTC ICE 候选收集
    async def ice(self, _):
        ice_config = {"iceServers": self.settings.ice_servers("browser")}
        if self.settings.browser_ice_relay_only:
            ice_config["iceTransportPolicy"] = "relay"
        return web.json_response(ice_config)

    # 根据服务实际能力向网页暴露可选择的模式、头像和语音引擎
    async def demo(self, _):
        return web.json_response(
            {
                "mode_picker": bool(self.settings.demo_mode_picker and self.settings.direct_render_url and (self.settings.render_reply_streaming or self.settings.render_url)),
                "avatar_renderer": bool(self.settings.direct_render_url),
                "avatar_reply": bool(self.settings.direct_render_url and self.settings.render_reply_streaming),
                "tts_engines": list(self.tts_settings),
            }
        )

    # 返回当前 HTTP 服务的就绪信息，供容器健康检查使用
    async def health(self, _):
        return web.json_response({"ready": True})

    # 返回静态页面文件，由浏览器加载交互界面
    async def index(self, _):
        return web.FileResponse(STATIC / "index.html")

    async def favicon(self, _):
        return web.FileResponse(STATIC / "favicon.svg")

    # 路由正则限制 mode 只能为 direct 或 conversation，映射到仓库内对应示例音频
    async def audio_sample(self, request):
        mode = request.match_info["mode"]
        return web.FileResponse(STATIC.parent / "assets" / f"demo-{mode}.mp3")


# 依赖注入：由一个 StudioApp 把共享会话管理器、配置、HTTP 客户端字典提供给各 API 模块
def create_app(settings):
    studio = StudioApp(settings)
    # middlewares 定义统一请求检查；client_max_size 是普通请求体限制，专用上传接口另有较大限制
    application = web.Application(middlewares=[studio.protect], client_max_size=128 * 1024)
    application.cleanup_ctx.append(studio.lifespan)

    avatars = AvatarAPI(settings, studio.tts_providers)
    diagnostics = DiagnosticsAPI(settings, studio.sessions, studio.capture_writers, studio.get_session)
    webrtc = WebRTCAPI(settings, studio.sessions, studio.tts_providers, studio.capture_writers, avatars, StudioTrack)
    # 将 HTTP 方法与路径绑定到具体处理函数；路径中的花括号定义动态参数
    application.add_routes(
        [
            web.get("/", studio.index),
            web.get("/favicon.ico", studio.favicon),
            web.static("/static", STATIC),
            web.get("/healthz", studio.health),
            web.get(r"/samples/{mode:direct|conversation}.mp3", studio.audio_sample),
            web.get("/api/demo", studio.demo),
            web.get("/api/avatars", avatars.list_avatars),
            web.post("/api/avatars", avatars.upload_avatar),
            web.get("/api/ice", studio.ice),
            web.post("/api/rtc", webrtc.offer),
            web.get("/api/sessions/{session}/trace", diagnostics.trace),
            web.get("/api/sessions/{session}/capture", diagnostics.capture_status),
            web.get("/api/sessions/{session}/capture.zip", diagnostics.export_session),
            web.get("/api/sessions/{session}/turns", diagnostics.turn_list),
            web.get("/api/sessions/{session}/turns/{turn}", diagnostics.export_turn),
            web.delete("/api/sessions/{session}", studio.close_session),
        ]
    )
    return application


async def _watch_stop(path):
    while not path.exists():
        await asyncio.sleep(0.5)
    raise web.GracefulExit()


# 程序主入口加载环境配置和日志设置，再运行 aiohttp HTTP 服务器的事件循环
def main():
    logging.basicConfig(level=logging.INFO)
    config = Settings.load(sip_env=Path(__file__).resolve().parents[3] / ".env")
    web.run_app(create_app(config), host=config.bind_host, port=config.port)
