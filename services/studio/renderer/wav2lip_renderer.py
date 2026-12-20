"""原声直驱的 OpenVINO Wav2Lip Renderer，独立于 Studio 进程运行。

功能：OpenVINO Wav2Lip 渲染服务（独立进程），提供直驱与对话渲染。
上游：Studio 通过 WebSocket/HTTP 连接；命令行独立启动。
下游：avatar/assets.py、avatar/s3fd.py、config.py、renderer/protocol.py。
"""

import argparse  # 标准库 argparse：命令行参数解析
import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import io  # 标准库 io：内存字节流
import pickle  # 标准库 pickle：对象序列化
import re  # 标准库 re：正则表达式
import wave  # 标准库 wave：WAV 音频读写
from audioop import rms  # 标准库 audioop：PCM 音频算术
from functools import lru_cache, partial  # 标准库 functools：函数工具
from math import gcd  # 标准库 math：数学函数
from pathlib import Path  # 标准库 pathlib：文件路径

import av  # 第三方 PyAV：FFmpeg 音视频编解码
import cv2  # 第三方 OpenCV：图像处理
import numpy as np  # 第三方 NumPy：数组计算
import openvino as ov  # 第三方 OpenVINO：Intel 模型推理
from aiohttp import WSMsgType, web  # 第三方 aiohttp：异步 HTTP 客户端/服务端
from librosa.filters import mel as mel_filters  # 第三方 librosa：音频特征处理
from scipy import fft, signal  # 第三方 SciPy：信号处理

from ..avatar.assets import (  # 项目内：头像素材处理（格式/根目录/创建）
    PHOTO_FORMATS,
    VIDEO_FORMATS,
    XAVATAR_DEFAULT_ROOT,
    create_avatar,
)
from ..config import AVATAR_UPLOAD_MAX  # 项目内：运行配置 Settings
from .protocol import MAX_MESSAGE_BYTES, PAIR_HEADER, PCM_CHUNK_BYTES, SAMPLE_RATE  # 项目内：渲染协议常量

# 每块 PCM 为20ms，窗口包含左3块、当前4块（两组音画）及右8块上下文
LEFT = 3
RIGHT = 8
BATCH_CHUNKS = 4
WINDOW_CHUNKS = LEFT + BATCH_CHUNKS + RIGHT
# 两个 Mel 起始索引分别对应同一批的两幅画面；低于 IDLE_RMS 时使用原始待机图
MEL_STARTS = (4, 8)
IDLE_RMS = 32
DEFAULT_AVATAR_LIBRARY = Path(__file__).resolve().parents[1] / "assets" / "avatars"
# 流式 Renderer 输出720×1280，保持头像纵向分辨率
STREAM_SIZE = (720, 1280)


# 把任意源图片等比例缩放到固定输出画布，使用黑边填充多余区域而不拉伸人脸
def stream_frame(frame):
    width, height = STREAM_SIZE
    source_height, source_width = frame.shape[:2]
    if (source_width, source_height) == STREAM_SIZE:
        return frame
    # 取两个缩放比例中较小者，保证缩放后的完整图不会超过画布边界
    scale = min(width / source_width, height / source_height)
    resized_width = max(1, round(source_width * scale))
    resized_height = max(1, round(source_height * scale))
    image = cv2.resize(frame, (resized_width, resized_height),
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    top = (height - resized_height) // 2
    left = (width - resized_width) // 2
    return cv2.copyMakeBorder(image, top, height - resized_height - top,
                              left, width - resized_width - left, cv2.BORDER_CONSTANT)


# lru_cache 以尺寸缓存嘴部权重矩阵，避免每次人脸合成重复计算
@lru_cache(maxsize=32)
def mouth_weights(width, height):
    """软化嘴部周围的过渡，保留原画里的眼睛、脸颊和脸部外缘。"""
    # ogrid 生成坐标矩阵，hypot 计算与嘴部中心的归一化椭圆距离
    y, x = np.ogrid[:height, :width]
    distance = np.hypot((x / width - 0.5) / 0.44, (y / height - 0.73) / 0.23)
    # 裁剪并平滑权重，使嘴部与周围原头像逐渐过渡；另一权重与它互补
    weight = np.clip((1 - distance) / 0.38, 0, 1).astype(np.float32)
    weight = weight * weight * (3 - 2 * weight)
    return weight, 1 - weight


# 限制 pickle 反序列化能解析的类型，仅放行 NumPy 坐标需要的数据类型，避免加载任意 Python 类
class Coordinates(pickle.Unpickler):
    def find_class(self, module, name):
        if module == "numpy" and name == "dtype":
            return np.dtype
        if module in ("numpy.core.multiarray", "numpy._core.multiarray") and name == "scalar":
            return np._core.multiarray.scalar
        # 说明：坐标对象类型不符合预期（{module}.{name}）
        raise pickle.UnpicklingError(f"Unexpected coordinate type: {module}.{name}")


class Avatar:
    # 读取头像帧、人脸裁图及对应脸框坐标，三种数据必须数量和编号一致
    def __init__(self, directory):
        with (directory / "coords.pkl").open("rb") as source:
            self.boxes = Coordinates(source).load()
        self.frames = self.image_paths(directory / "full_imgs")
        self.faces = self.image_paths(directory / "face_imgs")
        if not self.boxes or self.frames.keys() != self.faces.keys() or len(self.boxes) != len(self.frames):
            # 说明：头像帧、裁剪图与坐标的数量必须一致
            raise ValueError("Avatar frames, crops and coordinates must match")
        # 按文件编号排序后建立索引；完整回复视频使用对齐到偶数像素的半分辨率
        self.indices = sorted(self.frames)
        height, width = self.frame(0)[0].shape[:2]
        self.reply_size = width // 4 * 2, height // 4 * 2

    # staticmethod 不依赖实例状态，只按目录生成 {序号: Path} 映射
    @staticmethod
    def image_paths(directory):
        return {int(path.stem): path for path in directory.iterdir()
                if path.suffix.lower() in (".jpg", ".jpeg", ".png")}

    # 缓存最近解码的64个头像帧，降低重复循环时的磁盘读取和图像解码开销
    @lru_cache(maxsize=64)
    def frame(self, index):
        key = self.indices[index]
        # np.frombuffer 将文件字节解释成 uint8 数组，OpenCV 解码成 H×W×3 的 BGR 像素
        full = cv2.imdecode(np.frombuffer(self.frames[key].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        face = cv2.imdecode(np.frombuffer(self.faces[key].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if full is None or face is None or face.shape != (256, 256, 3):
            # 说明：该 key 对应的头像帧或 256×256 裁剪图无效
            raise ValueError(f"Invalid avatar frame or 256×256 crop at {key}")
        # 将人脸位置坐标转为整数，并检查脸框完全位于原图有效范围内
        y1, y2, x1, x2 = map(int, self.boxes[index])
        if not (0 <= y1 < y2 <= full.shape[0] and 0 <= x1 < x2 <= full.shape[1]):
            # 说明：该 key 对应的人脸裁剪坐标无效
            raise ValueError(f"Invalid avatar crop coordinates at {key}")
        # Wav2Lip 输入为原人脸和下半脸被遮挡版本，拼接得到6通道 CHW 浮点数组并归一化
        masked = face.copy()
        masked[128:] = 0
        inputs = np.concatenate((masked, face), axis=2).transpose(2, 0, 1).astype(np.float32) / 255
        return full, (y1, y2, x1, x2), inputs

    # divmod 同时求循环轮数与偏移，奇数轮倒放、偶数轮正放，减少素材循环跳变
    def frame_index(self, sequence, first=0):
        turn, offset = divmod(sequence, len(self.indices) - first)
        return len(self.indices) - 1 - offset if turn % 2 else first + offset

    # 缓存已经编码的待机 JPEG，首次连接直接返回不用重复推理
    @lru_cache(maxsize=16)
    def encode_idle(self):
        success, jpeg = cv2.imencode(".jpg", stream_frame(self.frame(0)[0]))
        if not success:
            # 说明：无法编码待机头像
            raise ValueError("Cannot encode idle avatar")
        return jpeg.tobytes()


# Mel 类把 PCM 转成 Wav2Lip 需要的80维 Mel 频谱特征，__call__ 使实例可像函数一样调用
class Mel:
    def __init__(self):
        self.basis = mel_filters(sr=SAMPLE_RATE, n_fft=800, n_mels=80, fmin=55, fmax=7600)
        self.window = signal.windows.hann(800, sym=False).astype(np.float32)

    def __call__(self, pcm):
        # 以小端16位整数解释 PCM，转换浮点并除32768归一化为大约[-1,1]
        waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        # 预加重滤波突出高频成分，补零后按800样本窗、200样本步长截取音频
        waveform = signal.lfilter(np.array([1, -0.97], np.float32), [np.float32(1)], waveform)
        windows = np.lib.stride_tricks.sliding_window_view(np.pad(waveform, (400, 400)), 800)[::200]
        # 加 Hann 窗后做实数 FFT，取幅值并映射到 Mel 滤波器组及分贝范围
        spectrum = np.abs(fft.rfft(windows * self.window)).T
        db = 20 * np.log10(np.maximum(self.basis @ spectrum, 1e-5)) - 20
        normalized = np.clip(8 * (db + 100) / 100 - 4, -4, 4)
        # 归一化裁剪后取两段各16列，返回连续内存形状2×1×80×16供 GPU 输入
        return np.ascontiguousarray([normalized[:, start:start + 16] for start in MEL_STARTS])[:, None]


class Renderer:
    # 普通 Renderer 加载默认头像、并初始化 OpenVINO GPU 模型；当前模型批次固定为两帧
    def __init__(self, model_path, avatar_path, *, direct_first_frame=0):
        # 头像预取和推理已并行，避免 OpenCV 为单帧处理再创建大量线程。
        cv2.setNumThreads(1)
        self.avatar = Avatar(avatar_path)
        if not 0 <= direct_first_frame < len(self.avatar.indices):
            # 说明：直驱运动的起始帧超出了头像帧范围
            raise ValueError("Direct motion start is outside the avatar frames")
        self.direct_first_frame = direct_first_frame
        self.mel = Mel()
        self.reply_size = self.avatar.reply_size
        # 读取模型并核对音频与6通道人脸输入的实际形状，错误模型在启动时直接失败
        self.idle_jpeg = self.avatar.encode_idle()
        core = ov.Core()
        model = core.read_model(model_path)
        if [tuple(port.shape) for port in model.inputs] != [(2, 1, 80, 16), (2, 6, 256, 256)]:
            # 说明：需要 xavatar Wav2Lip 的输入：batch 大小为 2、裁剪图为 256×256
            raise ValueError("Expected xavatar Wav2Lip inputs with batch size 2 and 256×256 crops")
        self.model = core.compile_model(model, "GPU", {
            "PERFORMANCE_HINT": "LATENCY", "NUM_STREAMS": "2", "INFERENCE_PRECISION_HINT": ov.Type.f16,
        })
        # 按连续序号预取两张头像、人脸输入并 stack 成批次数组
        self.render(self.model.create_infer_request(), self.prepare(0), bytes(WINDOW_CHUNKS * PCM_CHUNK_BYTES))

    def prepare(self, sequence, first=0, *, avatar=None):
        avatar = avatar if avatar is not None else self.avatar
        frames = [avatar.frame(avatar.frame_index(sequence + i, first)) for i in range(2)]
        return frames, np.stack([frame[2] for frame in frames])

    # request.infer 是同步 GPU 推理调用；输入为两帧 Mel 频谱及对应的脸部张量
    def compose(self, request, batch, pcm, *, blend_mouth=False):
        frames, inputs = batch
        output = request.infer([self.mel(pcm), inputs], share_inputs=True)[0]
        # 网络输出由 NCHW 改 NHWC、裁剪并转8位像素，再缩放到原图脸部位置
        images = np.clip(output.transpose(0, 2, 3, 1) * 255, 0, 255).astype(np.uint8)
        for image, (full, (y1, y2, x1, x2), _) in zip(images, frames, strict=True):
            canvas = full.copy()
            # 对自选头像启用嘴部软融合，保留眼睛和脸部边缘
            size = (x2 - x1, y2 - y1)
            face = cv2.resize(image, size)
            if blend_mouth:
                face = cv2.blendLinear(face, full[y1:y2, x1:x2], *mouth_weights(*size))
            canvas[y1:y2, x1:x2] = face
            yield canvas

    def render(self, request, batch, pcm, *, idle_frames=False, blend_mouth=False):
        # 先判断两组音频是否真的有声；静音帧直接使用原头像，减少不必要的 GPU 推理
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
        # 每张最终完整画面等比转换到流式尺寸并以 JPEG 压缩，校验 WS 消息体积上限
        for canvas in canvases:
            success, encoded = cv2.imencode(".jpg", stream_frame(canvas), [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not success or encoded.nbytes + PAIR_HEADER.size + 2 * PCM_CHUNK_BYTES >= MAX_MESSAGE_BYTES:
                # 说明：头像帧超过了 Renderer 的 JPEG 消息大小上限
                raise ValueError("Avatar frame exceeds the Renderer JPEG message limit")
            pictures.append(encoded.tobytes())
        return pictures

    # 完整 WAV 批量渲染用于非实时视频接口，输出完整的 MP4 文件字节
    def render_wav(self, data):
        with wave.open(io.BytesIO(data), "rb") as source:
            rate = source.getframerate()
            samples = source.getnframes()
            if (source.getnchannels() != 1 or source.getsampwidth() != 2 or not 8000 <= rate <= 48000
                    or not 0 < samples <= rate * 15):
                # 说明：需要单声道 16 位 PCM，最长 15 秒
                raise ValueError("Expected up to 15 seconds of mono 16-bit PCM")
            # PCM 样本数必须与 WAV 头一致，否则说明文件不完整
            audio = np.frombuffer(source.readframes(samples), dtype="<i2")
            if len(audio) != samples:
                # 说明：WAV 数据不完整
                raise ValueError("Incomplete WAV data")
        # 若输入不是16kHz，用最大公约数约简多相重采样的倍率
        if rate != SAMPLE_RATE:
            divisor = gcd(rate, SAMPLE_RATE)
            audio = signal.resample_poly(audio.astype(np.float32), SAMPLE_RATE // divisor, rate // divisor)
        # 将浮点样本四舍五入并限制到 int16 范围，再转换为小端 PCM
        pcm = np.rint(audio).clip(-32768, 32767).astype("<i2").tobytes()
        # 每个40ms音画配对包含1280字节PCM（16kHz、每采样2字节），按此换算帧数，末尾不足一帧时向上取整
        frame_bytes = 2 * PCM_CHUNK_BYTES
        frames = (len(pcm) + frame_bytes - 1) // frame_bytes
        # 在音频前后补零，满足 Wav2Lip 左右上下文窗口的推理要求
        pcm = bytes(LEFT * PCM_CHUNK_BYTES) + pcm + bytes(WINDOW_CHUNKS * PCM_CHUNK_BYTES)
        # 创建本次推理请求与内存输出；PyAV 写入 H264 编码的 MP4，实际帧率25fps
        inference = self.model.create_infer_request()
        output = io.BytesIO()
        with av.open(output, "w", format="mp4") as video:
            stream = video.add_stream("libx264", rate=25, options={"preset": "ultrafast"})
            stream.width, stream.height = self.reply_size
            stream.pix_fmt = "yuv420p"
            # 每批生成两帧，若尾批只有一帧则停止写入多余画面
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
            # 所有帧写完后刷新编码器内部延迟帧到 MP4 容器
            for packet in stream.encode():
                video.mux(packet)
        return output.getvalue()

    # HTTP 批量接口将同步 GPU/视频编码交给线程，拒绝格式错误的 WAV
    async def batch(self, request):
        data = await request.read()
        try:
            result = await asyncio.to_thread(self.render_wav, data)
        except (EOFError, ValueError, wave.Error) as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        return web.Response(body=result, content_type="video/mp4")

    async def idle(self, request):
        return web.Response(body=self.idle_jpeg, content_type="image/jpeg")

    # 实时 WebSocket 接收20ms PCM块，每收齐一个带前后文的窗口发出两个音画配对
    async def stream(self, request, *, avatar=None):
        avatar = avatar if avatar is not None else self.avatar
        ws = web.WebSocketResponse(max_msg_size=PCM_CHUNK_BYTES + 1, heartbeat=15)
        await ws.prepare(request)
        # 每条连接创建自己的 infer_request、左侧静音块和返回序号；预取队列最大4批
        inference = self.model.create_infer_request()
        chunks = [bytes(PCM_CHUNK_BYTES)] * LEFT
        sequence = 0
        prepared = asyncio.Queue(maxsize=4)
        # reply 标志区分对话与原声直驱，决定默认头像的起始动作和待机处理
        reply = request.query.get("reply") == "1"
        first = self.direct_first_frame if not reply and avatar is self.avatar else 0
        # partial 预先绑定 render 的静音与嘴部融合参数，后续每批只传入推理请求、图和音频窗
        render = partial(self.render, idle_frames=True, blend_mouth=avatar is not self.avatar)

        # emit 等待已预取的人脸批次，补齐音频窗口并把同步推理放到工作线程
        async def emit(count):
            nonlocal sequence
            batch = await prepared.get()
            window = b"".join(chunks).ljust(WINDOW_CHUNKS * PCM_CHUNK_BYTES, b"\0")
            pictures = await asyncio.to_thread(render, inference, batch, window)
            # 从上下文窗提取当前画面对应的40ms音频，按二进制协议附序号和图片发送
            for offset, picture in enumerate(pictures[:count]):
                pcm = b"".join(chunks[LEFT + 2 * offset:LEFT + 2 * offset + 2])
                await ws.send_bytes(PAIR_HEADER.pack(sequence) + pcm + picture)
                sequence += 1
            # 窗口每次推进当前4块音频，留下后文供下一批复用
            del chunks[:BATCH_CHUNKS]

        # 预取任务并行读取、解码下一批头像图，避免 GPU 等待文件读取；满队列时自动背压
        async def prefetch():
            index = 0
            while True:
                batch = await asyncio.to_thread(self.prepare, index, first, avatar=avatar)
                await prepared.put(batch)
                index += 2

        # 结构化并发保证 WebSocket 退出时预取任务也会被取消并等待清理
        async with asyncio.TaskGroup() as group:
            task = group.create_task(prefetch())
            try:
                async for message in ws:
                    # 文本 end 为正常请求冲刷尾部音频；补足上下文后输出剩余配对再回复 done
                    if message.type == WSMsgType.TEXT and message.data == "end":
                        while len(chunks) >= LEFT + 2:
                            await emit(min(2, (len(chunks) - LEFT) // 2))
                        await ws.send_str("done")
                        break
                    # 每个二进制帧必须精确匹配20ms PCM 块长度，否则以 WS 1003 错误关闭
                    if message.type != WSMsgType.BINARY or len(message.data) != PCM_CHUNK_BYTES:
                        await ws.close(code=1003)
                        break
                    # 只有累计足够上下文才运行一次模型推理；每批最多产出两组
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


# 创建独立 Renderer HTTP 应用，提供头像选择、上传、批量视频及实时流路由
def create_app(renderer, avatar_library=None, *, xavatar_root=XAVATAR_DEFAULT_ROOT, xavatar_python=None):
    app = web.Application(client_max_size=1536 * 1024)
    # 异步锁控制头像生成并发；当部署缺少制作脚本时仅允许选择已有头像
    upload_lock = asyncio.Lock()
    # 缺少生成脚本时仍允许选择已有头像。
    can_upload = avatar_library is not None and (xavatar_root / "avatars/wav2lip/genavatar_ext.py").is_file()

    # 扫描头像库，只接受32位十六进制 ID 和存在名称标记的目录，排序后供页面展示
    def list_avatars():
        if avatar_library is None or not avatar_library.is_dir():
            return []
        result = []
        for directory in avatar_library.iterdir():
            marker = directory / "name.txt"
            if re.fullmatch(r"[0-9a-f]{32}", directory.name) and marker.is_file():
                result.append({"id": directory.name, "name": marker.read_text(encoding="utf-8")})
        return sorted(result, key=lambda item: (item["name"].casefold(), item["id"]))

    # 按头像 ID 缓存最多8个 Avatar 对象，减少同一素材反复读取
    @lru_cache(maxsize=8)
    def load_avatar(identifier):
        return Avatar(avatar_library / identifier)

    # 对客户端指定的头像 ID 做格式和文件检查；加载素材在工作线程中执行
    async def selected_avatar(identifier):
        if (avatar_library is None or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                or not (avatar_library / identifier / "name.txt").is_file()):
            raise web.HTTPNotFound(text="头像不存在")
        try:
            return await asyncio.to_thread(load_avatar, identifier)
        except (OSError, ValueError, pickle.UnpicklingError) as error:
            raise web.HTTPBadRequest(text="头像素材无法读取") from error

    # 请求携带 avatar 参数就选择自定义头像，否则使用默认头像
    async def stream(request):
        identifier = request.query.get("avatar")
        if identifier is None:
            return await renderer.stream(request)
        avatar = await selected_avatar(identifier)
        return await renderer.stream(request, avatar=avatar)

    # 待机图片也根据相同的 avatar 参数返回，避免连接时先显示错误角色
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

    # 上传制作入口依次校验启用状态、表单类型、大小与并发锁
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
        # 锁内检查头像总数并解析 multipart 表单；上限20个，避免无限新增素材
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
                # 验证名称长度、可显示字符及上传文件扩展名，不直接使用用户文件名作为路径
                name, media = form.get("name", ""), form.get("media")
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or not name.strip().isprintable():
                    raise web.HTTPBadRequest(text="请输入 1 到 40 个可显示字符作为头像名称")
                suffix = Path(media.filename).suffix.lower() if isinstance(media, web.FileField) else ""
                if suffix not in PHOTO_FORMATS and suffix not in VIDEO_FORMATS:
                    raise web.HTTPUnsupportedMediaType(text="请上传 JPG、PNG、MP4、MOV 或 WebM")
                # 将文件读取和头像生成放到工作线程；create_avatar 会构造、校验并保存独立头像目录
                data = await asyncio.to_thread(media.file.read)
                avatar = await asyncio.to_thread(create_avatar, avatar_library, name.strip(), data, suffix,
                                                 xavatar_root=xavatar_root, python=xavatar_python, validate=Avatar)
            except ValueError as error:
                raise web.HTTPBadRequest(text=str(error)) from error
            except ImportError as error:
                raise web.HTTPServiceUnavailable(text=str(error)) from error
            # 请求成功、失败或取消时统一关闭 multipart 临时文件对象
            finally:
                for field in form.values():
                    if isinstance(field, web.FileField):
                        field.file.close()
        return web.json_response(avatar, status=201)

    # 注册 WS /stream、HTTP /render、/idle 和头像目录接口
    app.router.add_get("/stream", stream)
    app.router.add_post("/render", renderer.batch)
    app.router.add_get("/idle", idle)
    app.router.add_get("/avatars", avatars)
    app.router.add_post("/avatars", upload)
    return app


# argparse 解析命令行的模型/头像路径、监听地址、端口以及可选头像制作依赖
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
    # 本地 S3FD 模式在开始服务前核对权重文件校验值，避免运行中自动下载
    if args.local_s3fd:
        from ..avatar.s3fd import verified  # 项目内：S3FD 权重校验
        weights = args.xavatar_root / "avatars/wav2lip/face_detection/detection/sfd/s3fd.pth"
        if not verified(weights):
            parser.error("S3FD 权重缺失或校验失败，请先执行 bash bin/demo prepare-avatar")
    # 加载模型资源并启动 HTTP Renderer 服务；Studio 通过模型配置地址访问它
    renderer = Renderer(args.model, args.avatar, direct_first_frame=args.direct_first_frame)
    web.run_app(create_app(renderer, args.avatar_library, xavatar_root=args.xavatar_root,
                           xavatar_python=args.xavatar_python), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
