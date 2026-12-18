"""原声直驱的 OpenVINO Wav2Lip Renderer，独立于 Studio 进程运行。"""

import argparse
import asyncio
import io
import pickle
import re
import wave
from audioop import rms
from functools import lru_cache, partial
from math import gcd
from pathlib import Path

import av
import cv2
import numpy as np
import openvino as ov
from aiohttp import WSMsgType, web
from librosa.filters import mel as mel_filters
from scipy import fft, signal

from ..avatar.assets import (
    PHOTO_FORMATS,
    VIDEO_FORMATS,
    XAVATAR_DEFAULT_ROOT,
    create_avatar,
)
from ..config import AVATAR_UPLOAD_MAX
from .protocol import MAX_MESSAGE_BYTES, PAIR_HEADER, PCM_CHUNK_BYTES, SAMPLE_RATE

LEFT = 3
RIGHT = 8
BATCH_CHUNKS = 4
WINDOW_CHUNKS = LEFT + BATCH_CHUNKS + RIGHT
MEL_STARTS = (4, 8)
IDLE_RMS = 32
DEFAULT_AVATAR_LIBRARY = Path(__file__).resolve().parents[1] / "assets" / "avatars"
STREAM_SIZE = (720, 1280)


def stream_frame(frame):
    width, height = STREAM_SIZE
    source_height, source_width = frame.shape[:2]
    if (source_width, source_height) == STREAM_SIZE:
        return frame
    scale = min(width / source_width, height / source_height)
    resized_width = max(1, round(source_width * scale))
    resized_height = max(1, round(source_height * scale))
    image = cv2.resize(frame, (resized_width, resized_height),
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    top = (height - resized_height) // 2
    left = (width - resized_width) // 2
    return cv2.copyMakeBorder(image, top, height - resized_height - top,
                              left, width - resized_width - left, cv2.BORDER_CONSTANT)


@lru_cache(maxsize=32)
def mouth_weights(width, height):
    """软化嘴部周围的过渡，保留原画里的眼睛、脸颊和脸部外缘。"""
    y, x = np.ogrid[:height, :width]
    distance = np.hypot((x / width - 0.5) / 0.44, (y / height - 0.73) / 0.23)
    weight = np.clip((1 - distance) / 0.38, 0, 1).astype(np.float32)
    weight = weight * weight * (3 - 2 * weight)
    return weight, 1 - weight


class Coordinates(pickle.Unpickler):
    def find_class(self, module, name):
        if module == "numpy" and name == "dtype":
            return np.dtype
        if module in ("numpy.core.multiarray", "numpy._core.multiarray") and name == "scalar":
            return np._core.multiarray.scalar
        raise pickle.UnpicklingError(f"Unexpected coordinate type: {module}.{name}")


class Avatar:
    def __init__(self, directory):
        with (directory / "coords.pkl").open("rb") as source:
            self.boxes = Coordinates(source).load()
        self.frames = self.image_paths(directory / "full_imgs")
        self.faces = self.image_paths(directory / "face_imgs")
        if not self.boxes or self.frames.keys() != self.faces.keys() or len(self.boxes) != len(self.frames):
            raise ValueError("Avatar frames, crops and coordinates must match")
        self.indices = sorted(self.frames)
        height, width = self.frame(0)[0].shape[:2]
        self.reply_size = width // 4 * 2, height // 4 * 2

    @staticmethod
    def image_paths(directory):
        return {int(path.stem): path for path in directory.iterdir()
                if path.suffix.lower() in (".jpg", ".jpeg", ".png")}

    @lru_cache(maxsize=64)
    def frame(self, index):
        key = self.indices[index]
        full = cv2.imdecode(np.frombuffer(self.frames[key].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        face = cv2.imdecode(np.frombuffer(self.faces[key].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if full is None or face is None or face.shape != (256, 256, 3):
            raise ValueError(f"Invalid avatar frame or 256×256 crop at {key}")
        y1, y2, x1, x2 = map(int, self.boxes[index])
        if not (0 <= y1 < y2 <= full.shape[0] and 0 <= x1 < x2 <= full.shape[1]):
            raise ValueError(f"Invalid avatar crop coordinates at {key}")
        masked = face.copy()
        masked[128:] = 0
        inputs = np.concatenate((masked, face), axis=2).transpose(2, 0, 1).astype(np.float32) / 255
        return full, (y1, y2, x1, x2), inputs

    def frame_index(self, sequence, first=0):
        turn, offset = divmod(sequence, len(self.indices) - first)
        return len(self.indices) - 1 - offset if turn % 2 else first + offset

    @lru_cache(maxsize=16)
    def encode_idle(self):
        success, jpeg = cv2.imencode(".jpg", stream_frame(self.frame(0)[0]))
        if not success:
            raise ValueError("Cannot encode idle avatar")
        return jpeg.tobytes()


class Mel:
    def __init__(self):
        self.basis = mel_filters(sr=SAMPLE_RATE, n_fft=800, n_mels=80, fmin=55, fmax=7600)
        self.window = signal.windows.hann(800, sym=False).astype(np.float32)

    def __call__(self, pcm):
        waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        waveform = signal.lfilter(np.array([1, -0.97], np.float32), [np.float32(1)], waveform)
        windows = np.lib.stride_tricks.sliding_window_view(np.pad(waveform, (400, 400)), 800)[::200]
        spectrum = np.abs(fft.rfft(windows * self.window)).T
        db = 20 * np.log10(np.maximum(self.basis @ spectrum, 1e-5)) - 20
        normalized = np.clip(8 * (db + 100) / 100 - 4, -4, 4)
        return np.ascontiguousarray([normalized[:, start:start + 16] for start in MEL_STARTS])[:, None]


class Renderer:
    def __init__(self, model_path, avatar_path, *, direct_first_frame=0):
        # 头像预取和推理已并行，避免 OpenCV 为单帧处理再创建大量线程。
        cv2.setNumThreads(1)
        self.avatar = Avatar(avatar_path)
        if not 0 <= direct_first_frame < len(self.avatar.indices):
            raise ValueError("Direct motion start is outside the avatar frames")
        self.direct_first_frame = direct_first_frame
        self.mel = Mel()
        self.reply_size = self.avatar.reply_size
        self.idle_jpeg = self.avatar.encode_idle()
        core = ov.Core()
        model = core.read_model(model_path)
        if [tuple(port.shape) for port in model.inputs] != [(2, 1, 80, 16), (2, 6, 256, 256)]:
            raise ValueError("Expected xavatar Wav2Lip inputs with batch size 2 and 256×256 crops")
        self.model = core.compile_model(model, "GPU", {
            "PERFORMANCE_HINT": "LATENCY", "NUM_STREAMS": "2", "INFERENCE_PRECISION_HINT": ov.Type.f16,
        })
        self.render(self.model.create_infer_request(), self.prepare(0), bytes(WINDOW_CHUNKS * PCM_CHUNK_BYTES))

    def prepare(self, sequence, first=0, *, avatar=None):
        avatar = avatar if avatar is not None else self.avatar
        frames = [avatar.frame(avatar.frame_index(sequence + i, first)) for i in range(2)]
        return frames, np.stack([frame[2] for frame in frames])

    def compose(self, request, batch, pcm, *, blend_mouth=False):
        frames, inputs = batch
        output = request.infer([self.mel(pcm), inputs], share_inputs=True)[0]
        images = np.clip(output.transpose(0, 2, 3, 1) * 255, 0, 255).astype(np.uint8)
        for image, (full, (y1, y2, x1, x2), _) in zip(images, frames, strict=True):
            canvas = full.copy()
            size = (x2 - x1, y2 - y1)
            face = cv2.resize(image, size)
            if blend_mouth:
                face = cv2.blendLinear(face, full[y1:y2, x1:x2], *mouth_weights(*size))
            canvas[y1:y2, x1:x2] = face
            yield canvas

    def render(self, request, batch, pcm, *, idle_frames=False, blend_mouth=False):
        pictures = []
        if idle_frames:
            # 静音帧沿用同一头像序列，避免推理窗口残留的语音驱动待机口型。
            originals = [frame[0] for frame in batch[0]]
            voiced = [rms(pcm[start:start + 2 * PCM_CHUNK_BYTES], 2) >= IDLE_RMS
                      for start in (LEFT * PCM_CHUNK_BYTES, (LEFT + 2) * PCM_CHUNK_BYTES)]
            if any(voiced):
                canvases = [rendered if use_lip else original for rendered, use_lip, original in
                            zip(self.compose(request, batch, pcm, blend_mouth=blend_mouth),
                                voiced, originals, strict=True)]
            else:
                canvases = originals
        else:
            canvases = self.compose(request, batch, pcm, blend_mouth=blend_mouth)
        for canvas in canvases:
            success, encoded = cv2.imencode(".jpg", stream_frame(canvas), [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not success or encoded.nbytes + PAIR_HEADER.size + 2 * PCM_CHUNK_BYTES >= MAX_MESSAGE_BYTES:
                raise ValueError("Avatar frame exceeds the Renderer JPEG message limit")
            pictures.append(encoded.tobytes())
        return pictures

    def render_wav(self, data):
        with wave.open(io.BytesIO(data), "rb") as source:
            rate = source.getframerate()
            samples = source.getnframes()
            if (source.getnchannels() != 1 or source.getsampwidth() != 2 or not 8000 <= rate <= 48000
                    or not 0 < samples <= rate * 15):
                raise ValueError("Expected up to 15 seconds of mono 16-bit PCM")
            audio = np.frombuffer(source.readframes(samples), dtype="<i2")
            if len(audio) != samples:
                raise ValueError("Incomplete WAV data")
        if rate != SAMPLE_RATE:
            divisor = gcd(rate, SAMPLE_RATE)
            audio = signal.resample_poly(audio.astype(np.float32), SAMPLE_RATE // divisor, rate // divisor)
        pcm = np.rint(audio).clip(-32768, 32767).astype("<i2").tobytes()
        frame_bytes = 2 * PCM_CHUNK_BYTES
        frames = (len(pcm) + frame_bytes - 1) // frame_bytes
        pcm = bytes(LEFT * PCM_CHUNK_BYTES) + pcm + bytes(WINDOW_CHUNKS * PCM_CHUNK_BYTES)
        inference = self.model.create_infer_request()
        output = io.BytesIO()
        with av.open(output, "w", format="mp4") as video:
            stream = video.add_stream("libx264", rate=25, options={"preset": "ultrafast"})
            stream.width, stream.height = self.reply_size
            stream.pix_fmt = "yuv420p"
            for index in range(0, frames, 2):
                start = index * frame_bytes
                window = pcm[start:start + WINDOW_CHUNKS * PCM_CHUNK_BYTES]
                for offset, picture in enumerate(self.compose(inference, self.prepare(index), window)):
                    if index + offset >= frames:
                        break
                    resized = cv2.resize(picture, (stream.width, stream.height), interpolation=cv2.INTER_AREA)
                    frame = av.VideoFrame.from_ndarray(resized, format="bgr24")
                    for packet in stream.encode(frame):
                        video.mux(packet)
            for packet in stream.encode():
                video.mux(packet)
        return output.getvalue()

    async def batch(self, request):
        data = await request.read()
        try:
            result = await asyncio.to_thread(self.render_wav, data)
        except (EOFError, ValueError, wave.Error) as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        return web.Response(body=result, content_type="video/mp4")

    async def idle(self, request):
        return web.Response(body=self.idle_jpeg, content_type="image/jpeg")

    async def stream(self, request, *, avatar=None):
        avatar = avatar if avatar is not None else self.avatar
        ws = web.WebSocketResponse(max_msg_size=PCM_CHUNK_BYTES + 1, heartbeat=15)
        await ws.prepare(request)
        inference = self.model.create_infer_request()
        chunks = [bytes(PCM_CHUNK_BYTES)] * LEFT
        sequence = 0
        prepared = asyncio.Queue(maxsize=4)
        reply = request.query.get("reply") == "1"
        first = self.direct_first_frame if not reply and avatar is self.avatar else 0
        render = partial(self.render, idle_frames=True, blend_mouth=avatar is not self.avatar)

        async def emit(count):
            nonlocal sequence
            batch = await prepared.get()
            window = b"".join(chunks).ljust(WINDOW_CHUNKS * PCM_CHUNK_BYTES, b"\0")
            pictures = await asyncio.to_thread(render, inference, batch, window)
            for offset, picture in enumerate(pictures[:count]):
                pcm = b"".join(chunks[LEFT + 2 * offset:LEFT + 2 * offset + 2])
                await ws.send_bytes(PAIR_HEADER.pack(sequence) + pcm + picture)
                sequence += 1
            del chunks[:BATCH_CHUNKS]

        async def prefetch():
            index = 0
            while True:
                batch = await asyncio.to_thread(self.prepare, index, first, avatar=avatar)
                await prepared.put(batch)
                index += 2

        async with asyncio.TaskGroup() as group:
            task = group.create_task(prefetch())
            try:
                async for message in ws:
                    if message.type == WSMsgType.TEXT and message.data == "end":
                        while len(chunks) >= LEFT + 2:
                            await emit(min(2, (len(chunks) - LEFT) // 2))
                        await ws.send_str("done")
                        break
                    if message.type != WSMsgType.BINARY or len(message.data) != PCM_CHUNK_BYTES:
                        await ws.close(code=1003)
                        break
                    chunks.append(message.data)
                    if len(chunks) != WINDOW_CHUNKS:
                        continue
                    await emit(2)
            except ConnectionResetError:
                # 用户断开时，正在推理的最后一批可能晚于 WebSocket 关闭。
                if not ws.closed and request.transport is not None and not request.transport.is_closing():
                    raise
            finally:
                task.cancel()
        return ws


def create_app(renderer, avatar_library=None, *, xavatar_root=XAVATAR_DEFAULT_ROOT, xavatar_python=None):
    app = web.Application(client_max_size=1536 * 1024)
    upload_lock = asyncio.Lock()
    # 缺少生成脚本时仍允许选择已有头像。
    can_upload = avatar_library is not None and (xavatar_root / "avatars/wav2lip/genavatar_ext.py").is_file()

    def list_avatars():
        if avatar_library is None or not avatar_library.is_dir():
            return []
        result = []
        for directory in avatar_library.iterdir():
            marker = directory / "name.txt"
            if re.fullmatch(r"[0-9a-f]{32}", directory.name) and marker.is_file():
                result.append({"id": directory.name, "name": marker.read_text(encoding="utf-8")})
        return sorted(result, key=lambda item: (item["name"].casefold(), item["id"]))

    @lru_cache(maxsize=8)
    def load_avatar(identifier):
        return Avatar(avatar_library / identifier)

    async def selected_avatar(identifier):
        if (avatar_library is None or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                or not (avatar_library / identifier / "name.txt").is_file()):
            raise web.HTTPNotFound(text="头像不存在")
        try:
            return await asyncio.to_thread(load_avatar, identifier)
        except (OSError, ValueError, pickle.UnpicklingError) as error:
            raise web.HTTPBadRequest(text="头像素材无法读取") from error

    async def stream(request):
        identifier = request.query.get("avatar")
        if identifier is None:
            return await renderer.stream(request)
        avatar = await selected_avatar(identifier)
        return await renderer.stream(request, avatar=avatar)

    async def idle(request):
        identifier = request.query.get("avatar")
        if identifier is None:
            return await renderer.idle(request)
        avatar = await selected_avatar(identifier)
        jpeg = await asyncio.to_thread(avatar.encode_idle)
        return web.Response(body=jpeg, content_type="image/jpeg")

    async def avatars(_):
        return web.json_response({"avatars": await asyncio.to_thread(list_avatars),
                                  "upload": can_upload})

    async def upload(request):
        if not can_upload:
            raise web.HTTPNotFound(text="头像上传未启用")
        if request.content_type != "multipart/form-data":
            raise web.HTTPUnsupportedMediaType(text="请使用文件上传表单")
        if request.content_length is None:
            raise web.HTTPLengthRequired()
        if request.content_length >= AVATAR_UPLOAD_MAX:
            raise web.HTTPRequestEntityTooLarge(max_size=AVATAR_UPLOAD_MAX, actual_size=request.content_length,
                                               text="素材需小于 32 MB")
        if upload_lock.locked():
            raise web.HTTPConflict(text="正在制作另一个头像，请稍后重试")
        async with upload_lock:
            if len(await asyncio.to_thread(list_avatars)) >= 20:
                raise web.HTTPConflict(text="头像库已达到 20 个上限")
            # multipart 解析由 aiohttp 写入临时文件；克隆请求的文件由此处理器关闭。
            request = request.clone(client_max_size=AVATAR_UPLOAD_MAX)
            try:
                form = await request.post()
            except ValueError as error:
                raise web.HTTPBadRequest(text="无法读取上传表单") from error
            try:
                name, media = form.get("name", ""), form.get("media")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or not name.strip().isprintable():
                    raise web.HTTPBadRequest(text="请输入 1 到 40 个可显示字符作为头像名称")
                suffix = Path(media.filename).suffix.lower() if isinstance(media, web.FileField) else ""
                if suffix not in PHOTO_FORMATS and suffix not in VIDEO_FORMATS:
                    raise web.HTTPUnsupportedMediaType(text="请上传 JPG、PNG、MP4、MOV 或 WebM")
                data = await asyncio.to_thread(media.file.read)
                avatar = await asyncio.to_thread(create_avatar, avatar_library, name.strip(), data, suffix,
                                                 xavatar_root=xavatar_root, python=xavatar_python, validate=Avatar)
            except ValueError as error:
                raise web.HTTPBadRequest(text=str(error)) from error
            except ImportError as error:
                raise web.HTTPServiceUnavailable(text=str(error)) from error
            finally:
                for field in form.values():
                    if isinstance(field, web.FileField):
                        field.file.close()
        return web.json_response(avatar, status=201)

    app.router.add_get("/stream", stream)
    app.router.add_post("/render", renderer.batch)
    app.router.add_get("/idle", idle)
    app.router.add_get("/avatars", avatars)
    app.router.add_post("/avatars", upload)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, help="OpenVINO INT8 XML")
    parser.add_argument("avatar", type=Path, help="xavatar avatar directory")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=29501)
    parser.add_argument("--direct-first-frame", type=int, default=0)
    parser.add_argument("--avatar-library", type=Path, default=DEFAULT_AVATAR_LIBRARY,
                        help="directory for avatars created in the Studio Demo")
    parser.add_argument("--xavatar-root", type=Path, default=XAVATAR_DEFAULT_ROOT,
                        help="xavatar checkout containing avatars/wav2lip/genavatar_ext.py")
    parser.add_argument("--xavatar-python", type=Path,
                        help="Python executable with xavatar generation dependencies (defaults to current Python)")
    parser.add_argument("--local-s3fd", action="store_true", help="仅使用预先校验的本地 S3FD 权重")
    args = parser.parse_args()
    if args.local_s3fd:
        from ..avatar.s3fd import verified
        weights = args.xavatar_root / "avatars/wav2lip/face_detection/detection/sfd/s3fd.pth"
        if not verified(weights):
            parser.error("S3FD 权重缺失或校验失败，请先执行 bash bin/demo prepare-avatar")
    renderer = Renderer(args.model, args.avatar, direct_first_frame=args.direct_first_frame)
    web.run_app(create_app(renderer, args.avatar_library, xavatar_root=args.xavatar_root,
                           xavatar_python=args.xavatar_python), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
