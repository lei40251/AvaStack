"""待机画面、整轮渲染及视频解码。

功能：向 Renderer 请求待机画面或整轮渲染，并解码返回的视频。
上游：providers/model_clients.py。
下游：providers/errors.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import io  # 标准库 io：内存字节流
import wave  # 标准库 wave：WAV 音频读写
from dataclasses import dataclass  # 标准库 dataclasses：数据类
from pathlib import Path  # 标准库 pathlib：文件路径

import aiohttp  # 第三方 aiohttp：异步 HTTP 客户端/服务端
import av  # 第三方 PyAV：FFmpeg 音视频编解码

from .errors import ProviderError  # 项目内：统一异常 ProviderError


# 保存解码后的视频数据与播放所需元信息
# dataclass 按字段自动生成构造函数，用一个对象描述视频帧列表、帧率和是否循环播放
@dataclass
class RenderedVideo:
    frames: list
    fps: float
    loop: bool = False


class RendererClient:
    # 借用应用共享的 HTTP 连接池及模型地址配置
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings

    # 读取会话待机画面，供首个流式渲染结果到达前使用。
    # 取 Renderer 的待机图片；显式 url 优先，未传入则使用服务配置的 /idle 请求
    async def idle_video(self, url=None):
        async with self.http.get(
            url or self.settings.render_url + "/idle", timeout=aiohttp.ClientTimeout(total=2)
        ) as response:
            response.raise_for_status()
            data = await response.read()
        # 视频解码涉及同步 CPU 操作，将其交给工作线程，避免堵塞 asyncio 事件循环
        video = await asyncio.to_thread(decode_video, data, native_size=True)
        return video.frames[0]

    # 将 PCM 包装为 WAV 发送给渲染服务，再解码返回的视频。
    async def render(self, pcm, trace):
        # 没有配置完整渲染接口时使用本地 demo.mp4 循环视频
        if not self.settings.render_url:
            trace.mark("render.demo_video")
            asset = Path(__file__).parents[1] / "assets" / "demo.mp4"
            return await asyncio.to_thread(decode_video, asset, loop=True)

        # BytesIO 是内存中的文件对象；wave 模块生成带格式信息的 WAV，无需落地临时文件
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            # WAV 参数依次包含1个声道、2字节采样宽度、采样率、初始帧数、压缩类型及说明
            wav.setparams((1, 2, self.settings.tts_sample_rate, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        # 以 WAV 格式将整轮声音提交 Renderer，再把返回的 MP4 累计至 bytearray
        async with self.http.post(
            self.settings.render_url + "/render",
            data=stream.getvalue(),
            headers={"Content-Type": "audio/wav"},
        ) as response:
            response.raise_for_status()
            data = bytearray()
            async for part in response.content.iter_chunked(64 * 1024):
                if not data:
                    trace.mark("render.first_bytes")
                data.extend(part)
                # 给完整视频响应设置32MB 上限，避免服务异常造成超大内存占用
                if len(data) > 32 * 1024 * 1024:
                    raise ProviderError("render_video_too_large")
        return await asyncio.to_thread(decode_video, data, native_size=self.settings.demo_mode_picker)


# 从返回的 MP4 解出视频帧及时间信息，供固定节拍媒体轨读取
# data 可为本地 Path 或内存字节串；统一转换为 PyAV 可打开的数据源
def decode_video(data, *, loop=False, native_size=False):
    source = str(data) if isinstance(data, Path) else io.BytesIO(data)
    with av.open(source) as container:
        # 选取第一个视频流并获取平均帧率；缺失时默认25FPS，超出合理范围报错
        stream = container.streams.video[0]
        fps = float(stream.average_rate or 25)
        if not 1 <= fps <= 60:
            # 说明：Renderer 返回的帧率不合法
            raise ProviderError("render_invalid_fps")
        frames = []
        # 解码帧数限制约15秒，阻止异常超长视频大量占用内存
        for frame in container.decode(stream):
            if len(frames) >= int(fps * 15) + 2:
                break
            # 转换为 yuv420p 像素格式供 RTP 编码器使用；Demo 保留原始尺寸，其余规格统一缩放
            frames.append(
                frame.reformat(
                    width=frame.width if native_size else 480,
                    height=frame.height if native_size else 270,
                    format="yuv420p",
                )
            )
    # 没有任何可解码帧则无法安排播放
    if not frames:
        raise ProviderError("render_no_frames")
    return RenderedVideo(frames, fps, loop=loop)
