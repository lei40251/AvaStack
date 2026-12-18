"""隔离验证用 Renderer，返回随原声幅度变化的测试画面。"""

from aiohttp import WSMsgType, web
from av import CodecContext, VideoFrame

from .protocol import PAIR_HEADER, PCM_CHUNK_BYTES


async def render(request):
    ws = web.WebSocketResponse(max_msg_size=PCM_CHUNK_BYTES + 1, heartbeat=15)
    await ws.prepare(request)
    encoder = CodecContext.create("mjpeg", "w")
    encoder.width = 320
    encoder.height = 180
    encoder.pix_fmt = "yuvj420p"
    first = None
    sequence = 0
    async for message in ws:
        if message.type != WSMsgType.BINARY or len(message.data) != PCM_CHUNK_BYTES:
            await ws.close(code=1003)
            break
        if first is None:
            first = message.data
            continue
        pcm = first + message.data
        first = None
        level = max(abs(sample) for sample in memoryview(pcm).cast("h"))
        frame = VideoFrame(encoder.width, encoder.height, encoder.pix_fmt)
        for plane, value in zip(frame.planes, (32 + min(190, level // 35), 128, 128)):
            plane.update(bytes([value]) * plane.buffer_size)
        picture, = encoder.encode(frame)
        await ws.send_bytes(PAIR_HEADER.pack(sequence) + pcm + bytes(picture))
        sequence += 1
    return ws


def main():
    app = web.Application()
    app.router.add_get("/stream", render)
    web.run_app(app, port=29501)


if __name__ == "__main__":
    main()
