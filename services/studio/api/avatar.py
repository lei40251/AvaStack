"""数字人列表、上传与渲染服务代理。

功能：头像库的 HTTP 接口：列表、上传，并代理转发到 Renderer 的 /avatars 接口。
上游：api/app.py（注册路由）；浏览器 /api/avatars。
下游：config.py；通过共享 HTTP 客户端请求 Renderer。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环

import aiohttp  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from aiohttp import web  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from yarl import URL  # 第三方 yarl：URL 解析与拼接

from ..config import AVATAR_UPLOAD_MAX  # 项目内：运行配置 Settings


class AvatarAPI:
    # 代理 Renderer 头像目录；异步 Lock 限制同一应用一次只处理一个头像制作请求
    def __init__(self, settings, tts_providers):
        self.settings = settings
        self.tts_providers = tts_providers
        self.upload_lock = asyncio.Lock()

    # 把 Studio 的头像 API 转发到当前 Renderer，不直接在 HTTP 服务中执行头像计算
    async def request_avatars(self, method="GET", *, data=None, content_type=None):
        if not self.settings.direct_render_url:
            raise web.HTTPNotFound(text="头像库未启用")
        # Renderer 原地址为 ws/wss，Yarl 的 with_scheme 和 with_name 生成对应的 HTTP /avatars 地址
        source = URL(self.settings.direct_render_url)
        url = source.with_scheme("https" if source.scheme == "wss" else "http").with_name("avatars")
        # multipart/form-data 的 Content-Type 含文件表单边界，上传时需保留原头部
        headers = {"Content-Type": content_type} if content_type else None
        # 头像生成耗时较长；目录列表查询只允许较短超时
        timeout = aiohttp.ClientTimeout(total=330 if method == "POST" else 3)
        try:
            # 使用默认引擎已经建立的共享 HTTP 连接池发请求；禁止重定向到其他服务
            async with self.tts_providers["melo"].http.request(
                method,
                url,
                data=data,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                # 部分业务错误原样转发给浏览器，其他响应作为 Renderer 服务异常返回502
                if response.status >= 400:
                    if response.status in (400, 404, 409, 413, 415, 503):
                        return web.Response(status=response.status, text=await response.text())
                    raise web.HTTPBadGateway(text="Renderer 头像库暂时不可用")
                return web.json_response(await response.json(), status=response.status)
        # 网络、JSON 解析和超时均统一转为网关错误；from error 保留原异常上下文
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            raise web.HTTPBadGateway(text="Renderer 头像库暂时不可用") from error

    async def list_avatars(self, _):
        return await self.request_avatars()

    # 上传入口先检查 Renderer 是否支持、表单格式及长度，再读取文件内容
    async def upload_avatar(self, request):
        if not self.settings.direct_render_url:
            raise web.HTTPNotFound(text="头像库未启用")
        if request.content_type != "multipart/form-data":
            raise web.HTTPUnsupportedMediaType(text="请使用文件上传表单")
        # 必须提供 Content-Length，且总请求体不得达到限制，避免读取超大上传内容
        if request.content_length is None:
            raise web.HTTPLengthRequired()
        if request.content_length >= AVATAR_UPLOAD_MAX:
            raise web.HTTPRequestEntityTooLarge(
                max_size=AVATAR_UPLOAD_MAX,
                actual_size=request.content_length,
                text="素材需小于 32 MB",
            )
        # 已有头像制作任务时返回409，而不是让大量上传任务在内存中排队
        if self.upload_lock.locked():
            raise web.HTTPConflict(text="正在制作另一个头像，请稍后重试")
        # async with 获取并释放异步锁；clone 在此专用请求放宽默认 HTTP 体积上限
        async with self.upload_lock:
            data = await request.clone(client_max_size=AVATAR_UPLOAD_MAX).read()
            return await self.request_avatars("POST", data=data, content_type=request.headers["Content-Type"])
