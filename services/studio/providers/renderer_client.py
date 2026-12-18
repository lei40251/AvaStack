"""待机画面、整轮渲染及视频解码。"""

import asyncio
import io
import wave
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import av

from .errors import ProviderError


# 保存解码后的视频数据与播放所需元信息
@dataclass
class RenderedVideo:
    frames: list
    fps: float
    loop: bool = False


class RendererClient:
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings

    # 读取会话待机画面，供首个流式渲染结果到达前使用。
    async def idle_video(self, url=None):
        async with self.http.get(
            url or self.settings.render_url + "/idle", timeout=aiohttp.ClientTimeout(total=2)
        ) as response:
            response.raise_for_status()
            data = await response.read()
        video = await asyncio.to_thread(decode_video, data, native_size=True)
        return video.frames[0]

    # 将 PCM 包装为 WAV 发送给渲染服务，再解码返回的视频。
    async def render(self, pcm, trace):
        if not self.settings.render_url:
            trace.mark("render.demo_video")
            asset = Path(__file__).parents[1] / "assets" / "demo.mp4"
            return await asyncio.to_thread(decode_video, asset, loop=True)

        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setparams((1, 2, self.settings.tts_sample_rate, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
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
                if len(data) > 32 * 1024 * 1024:
                    raise ProviderError("render_video_too_large")
        return await asyncio.to_thread(decode_video, data, native_size=self.settings.demo_mode_picker)


# 从返回的 MP4 解出视频帧及时间信息，供固定节拍媒体轨读取
def decode_video(data, *, loop=False, native_size=False):
    source = str(data) if isinstance(data, Path) else io.BytesIO(data)
    with av.open(source) as container:
        stream = container.streams.video[0]
        fps = float(stream.average_rate or 25)
        if not 1 <= fps <= 60:
            raise ProviderError("render_invalid_fps")
        frames = []
        for frame in container.decode(stream):
            if len(frames) >= int(fps * 15) + 2:
                break
            frames.append(
                frame.reformat(
                    width=frame.width if native_size else 480,
                    height=frame.height if native_size else 270,
                    format="yuv420p",
                )
            )
    if not frames:
        raise ProviderError("render_no_frames")
    return RenderedVideo(frames, fps, loop=loop)
