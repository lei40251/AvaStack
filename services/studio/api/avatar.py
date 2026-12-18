"""数字人列表、上传与渲染服务代理。"""

import asyncio

import aiohttp
from aiohttp import web
from yarl import URL

from ..config import AVATAR_UPLOAD_MAX


class AvatarAPI:
    def __init__(self, settings, tts_providers):
        self.settings = settings
        self.tts_providers = tts_providers
        self.upload_lock = asyncio.Lock()

    async def request_avatars(self, method="GET", *, data=None, content_type=None):
        if not self.settings.direct_render_url:
            raise web.HTTPNotFound(text="头像库未启用")
        source = URL(self.settings.direct_render_url)
        url = source.with_scheme("https" if source.scheme == "wss" else "http").with_name("avatars")
        headers = {"Content-Type": content_type} if content_type else None
        timeout = aiohttp.ClientTimeout(total=330 if method == "POST" else 3)
        try:
            async with self.tts_providers["melo"].http.request(
                method,
                url,
                data=data,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                if response.status >= 400:
                    if response.status in (400, 404, 409, 413, 415, 503):
                        return web.Response(status=response.status, text=await response.text())
                    raise web.HTTPBadGateway(text="Renderer 头像库暂时不可用")
                return web.json_response(await response.json(), status=response.status)
        except (aiohttp.ClientError, ValueError, TimeoutError) as error:
            raise web.HTTPBadGateway(text="Renderer 头像库暂时不可用") from error

    async def list_avatars(self, _):
        return await self.request_avatars()

    async def upload_avatar(self, request):
        if not self.settings.direct_render_url:
            raise web.HTTPNotFound(text="头像库未启用")
        if request.content_type != "multipart/form-data":
            raise web.HTTPUnsupportedMediaType(text="请使用文件上传表单")
        if request.content_length is None:
            raise web.HTTPLengthRequired()
        if request.content_length >= AVATAR_UPLOAD_MAX:
            raise web.HTTPRequestEntityTooLarge(
                max_size=AVATAR_UPLOAD_MAX,
                actual_size=request.content_length,
                text="素材需小于 32 MB",
            )
        if self.upload_lock.locked():
            raise web.HTTPConflict(text="正在制作另一个头像，请稍后重试")
        async with self.upload_lock:
            data = await request.clone(client_max_size=AVATAR_UPLOAD_MAX).read()
            return await self.request_avatars("POST", data=data, content_type=request.headers["Content-Type"])
