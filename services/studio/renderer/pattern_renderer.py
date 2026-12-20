"""隔离验证用 Renderer，返回随原声幅度变化的测试画面。

功能：隔离验证用的测试 Renderer，返回随原声音量变化的测试画面。
上游：命令行手动启动（python -m studio.renderer.pattern_renderer）。
下游：renderer/protocol.py。
"""

from aiohttp import WSMsgType, web  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from av import CodecContext, VideoFrame  # 第三方 PyAV：FFmpeg 音视频编解码

from .protocol import PAIR_HEADER, PCM_CHUNK_BYTES  # 项目内：渲染协议常量


# 测试用 WebSocket Renderer 根据输入音量生成亮暗变化画面，便于验证音画是否完整回传
async def render(request):
    ws = web.WebSocketResponse(max_msg_size=PCM_CHUNK_BYTES + 1, heartbeat=15)
    await ws.prepare(request)
    # 创建 MJPEG 编码器，输出320×180 YUV JPEG
    encoder = CodecContext.create("mjpeg", "w")
    encoder.width = 320
    encoder.height = 180
    encoder.pix_fmt = "yuvj420p"
    first = None
    sequence = 0
    async for message in ws:
        # 验证二进制 PCM 单块长度；收到无效消息按 WebSocket 类型错误关闭
        if message.type != WSMsgType.BINARY or len(message.data) != PCM_CHUNK_BYTES:
            await ws.close(code=1003)
            break
        # 每两块20ms输入合并成一组40ms PCM，与生产 Renderer 的协议相同
        if first is None:
            first = message.data
            continue
        pcm = first + message.data
        first = None
        # memoryview.cast(h) 将 PCM 字节解释为16位整数，最大绝对值作为音量
        level = max(abs(sample) for sample in memoryview(pcm).cast("h"))
        frame = VideoFrame(encoder.width, encoder.height, encoder.pix_fmt)
        # Y 平面填音量对应亮度，U/V 固定128生成灰度测试画面
        for plane, value in zip(frame.planes, (32 + min(190, level // 35), 128, 128)):
            plane.update(bytes([value]) * plane.buffer_size)
        # 单元素元组解包取出图像编码结果，按照序号+原始PCM+JPEG返回
        picture, = encoder.encode(frame)
        await ws.send_bytes(PAIR_HEADER.pack(sequence) + pcm + bytes(picture))
        sequence += 1
    return ws


# 独立启动测试 Renderer 路由，不调用真实 GPU 模型
def main():
    app = web.Application()
    app.router.add_get("/stream", render)
    web.run_app(app, port=29501)


if __name__ == "__main__":
    main()
