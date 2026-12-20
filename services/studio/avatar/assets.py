"""将 Demo 上传的照片和短视频转换为 Wav2Lip 头像素材。

功能：把上传的照片/短视频整理成 Wav2Lip 头像素材（人脸裁剪与坐标）。
上游：renderer/wav2lip_renderer.py（头像上传制作）。
下游：无项目内导入（使用 PyAV、OpenCV、NumPy）。
"""

import io  # 标准库 io：内存字节流
import logging  # 标准库 logging：日志记录
import os  # 标准库 os：环境变量与系统接口
import subprocess  # 标准库 subprocess：启动子进程
import sys  # 标准库 sys：解释器与模块路径
import tempfile  # 标准库 tempfile：临时文件/目录
from contextlib import closing  # 标准库 contextlib：上下文管理工具
from itertools import chain  # 标准库 itertools：迭代器工具
from pathlib import Path  # 标准库 pathlib：文件路径
from uuid import uuid4  # 标准库 uuid：生成唯一 ID

import av  # 第三方 PyAV：FFmpeg 音视频编解码
import cv2  # 第三方 OpenCV：图像处理
import numpy as np  # 第三方 NumPy：数组计算

# 生成头像的统一25fps、最大时长10秒及每帧可接受的像素数
FPS = 25
MAX_SECONDS = 10
MAX_PIXELS = 3840 * 2160
# 根据扩展名明确指定图库解码格式，避免上传文件名称与内容不一致时被自动当作其他格式
VIDEO_FORMATS = {".mp4": "mov", ".mov": "mov", ".webm": "matroska"}
PHOTO_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
# resolve 返回规范化路径；parents[4] 用于定位相邻的 xavatar 源码仓库
XAVATAR_DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "xavatar"
# 保存传给外部 Python -c 的脚本文本，脚本从 sys.argv 获取经过验证的素材文件名和生成ID
XAVATAR_GENERATE = (
    "import sys\n"
    "from avatars.wav2lip.genavatar_ext import generate_avatar\n"
    "kind, filename, avatar_id = sys.argv[1:]\n"
    "generate_avatar(avatar_id=avatar_id, img_size=256, face_det_batch_size=4, **{kind: filename})\n"
)


# 生成器逐张返回 BGR 图像数组；照片只 yield 一次，视频依时间戳抽取多帧
def source_frames(data, suffix):
    # Pillow 只在处理照片时导入，EXIF 方向校正避免横屏或倒置素材
    if suffix in PHOTO_FORMATS:
        from PIL import Image, ImageOps  # 第三方 Pillow：图像读写

        # BytesIO 将上传内容包装为内存文件；限制照片像素总量防止过大图片占用内存
        try:
            with Image.open(io.BytesIO(data), formats=[PHOTO_FORMATS[suffix]]) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("照片像素数不能超过 830 万")
                rgb = np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
                yield cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError("无法读取照片") from error
        return

    # PyAV 按指定容器格式读取视频，先验证首个视频轨及可获取的时长、宽高
    with av.open(io.BytesIO(data), format=VIDEO_FORMATS[suffix]) as video:
        if not video.streams.video:
            raise ValueError("文件中没有视频轨道")
        stream = video.streams.video[0]
        # stream.duration 与 time_base 相乘得到实际秒数，缺少可靠值则在逐帧解码时校验
        duration = float(stream.duration * stream.time_base) if stream.duration and stream.time_base else None
        if duration is not None and duration > MAX_SECONDS:
            raise ValueError(f"视频不能超过 {MAX_SECONDS} 秒")
        if stream.width * stream.height > MAX_PIXELS:
            raise ValueError("视频每帧像素数不能超过 830 万")
        # 按时间戳选帧，低帧率素材也保持原有动作速度。
        # FPS 和 ticks 控制25fps输出序列；previous 记录上一帧作为待采样图像
        fps = float(stream.average_rate or FPS)
        start = 0
        previous = None
        ticks = 0
        # 优先使用视频帧真实时间戳，否则按原始平均帧率推算，减去首帧时间从0开始
        for index, frame in enumerate(video.decode(stream)):
            timestamp = frame.time if frame.time is not None else index / fps
            if index == 0:
                start = timestamp
            elapsed = timestamp - start
            # 即使容器元数据不可靠，也按实际解码时长和最大帧数阻止超长素材
            if elapsed >= MAX_SECONDS or index >= MAX_SECONDS * 120:
                raise ValueError(f"只支持 {MAX_SECONDS} 秒以内、最高 120 fps 的视频")
            if frame.width * frame.height > MAX_PIXELS:
                raise ValueError("视频每帧像素数不能超过 830 万")
            # 在下一帧到达的时间前重复上一帧以保持原始动作速度，yield 使解码按需推进
            while previous is not None and ticks / FPS < elapsed:
                yield video_image(previous)
                ticks += 1
            previous = frame
        # 解码结束后按最后一帧及预计结束时间补齐25fps尾部帧
        if previous is not None:
            end = duration if duration is not None else min(MAX_SECONDS, elapsed + 1 / fps)
            while ticks / FPS < end:
                yield video_image(previous)
                ticks += 1


# 转成 OpenCV 使用的 BGR 像素，按视频旋转元数据矫正方向并保证数组连续
def video_image(frame):
    image = frame.to_ndarray(format="bgr24")
    return np.ascontiguousarray(np.rot90(image, round(getattr(frame, "rotation", 0) / 90)))


# height,width 是图像数组前两维；仅在最长边超限时缩放，输出偶数宽高以适配视频编码
def fit_frame(frame, max_edge):
    height, width = frame.shape[:2]
    scale = min(1, max_edge / max(height, width))
    size = (max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2))
    return frame if size == (width, height) else cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


# 把用户素材转换为 xavatar 能直接接受的规范文件；staging 为临时工作目录
def normalize_input(staging, data, suffix):
    """验证上传内容，向 xavatar 提供已校正方向的照片或 25 fps 视频。"""
    # closing 保证照片/视频生成器退出时释放底层解码资源
    with closing(source_frames(data, suffix)) as frames:
        # 单张图片输出为 PNG，返回外部生成函数所需的 image_path 关键字名和文件名
        if suffix in PHOTO_FORMATS:
            path = staging / "input.png"
            frame = fit_frame(next(frames), 1280)
            ok, image = cv2.imencode(".png", frame)
            if not ok:
                raise ValueError("无法编码照片")
            path.write_bytes(image.tobytes())
            return "image_path", path.name

        # 视频先读取一帧确定目标尺寸，素材为空则拒绝
        path = staging / "input.mp4"
        source = next(frames, None)
        if source is None:
            raise ValueError("素材中没有可用画面")
        first = fit_frame(source, 960)
        # 用 PyAV 创建25fps、H264、YUV420p 的 MP4 文件
        with av.open(str(path), "w") as video:
            stream = video.add_stream("libx264", rate=FPS, options={"preset": "ultrafast", "crf": "15"})
            stream.height, stream.width = first.shape[:2]
            stream.pix_fmt = "yuv420p"
            # chain 把已读取的首帧与后续生成器拼接；逐帧编码并复用统一尺寸
            for frame in chain((first,), (fit_frame(frame, 960) for frame in frames)):
                if frame.shape != first.shape:
                    raise ValueError("视频各帧的尺寸必须一致")
                for packet in stream.encode(av.VideoFrame.from_ndarray(frame, format="bgr24")):
                    video.mux(packet)
            # 最后刷新编码器尚未写出的延迟数据包，保证 MP4 完整
            for packet in stream.encode():
                video.mux(packet)
        return "video_path", path.name


def create_avatar(root, name, data, suffix, *, xavatar_root, python, validate):
    """调用原 xavatar 生成函数，校验完整素材后再发布。"""
    # resolve 转为绝对规范路径；检查外部人脸素材制作脚本是否存在
    xavatar_root = xavatar_root.resolve()
    if not (xavatar_root / "avatars/wav2lip/genavatar_ext.py").is_file():
        raise ImportError("请通过 --xavatar-root 指定包含原头像生成脚本的 xavatar 目录")
    # UUID 是头像的目录标识，名称仅用于用户展示，避免将用户输入当路径
    identifier = uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    # TemporaryDirectory 在头像库同一文件系统内创建临时目录，退出时自动移除中间文件
    with tempfile.TemporaryDirectory(prefix=".avatar-", dir=root) as staging:
        staging = Path(staging).resolve()
        try:
            # 先统一方向/尺寸/帧率并校验输入，再交给外部制作脚本
            media_arg, filename = normalize_input(staging, data, suffix)
        except av.FFmpegError as error:
            raise ValueError("无法解码或转换视频") from error
        # 复制环境变量给子进程；PYTHONPATH 加入 xavatar 源码目录，限制 CPU 底层线程数
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(xavatar_root), env.get("PYTHONPATH"))))
        env.setdefault("OMP_NUM_THREADS", "4")
        env.setdefault("MKL_NUM_THREADS", "4")
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            # subprocess.run 启动指定 Python，只传 argv 列表而不拼 shell 命令；最长运行300秒
            result = subprocess.run(
                [str(python or sys.executable), "-c", XAVATAR_GENERATE, media_arg, filename, identifier],
                cwd=staging, env=env, check=False, capture_output=True, encoding="utf-8", errors="replace", timeout=300,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        # 缺失解释器或超时分别转为易懂的业务异常，并保留原始异常链
        except FileNotFoundError as error:
            raise ImportError("请通过 --xavatar-python 指定可运行 xavatar 的 Python 环境") from error
        except subprocess.TimeoutExpired as error:
            raise ValueError("制作头像超时，请用更短的素材重试") from error
        # 子进程非零退出码意味着生成失败；只记录有限长度的 stderr，避免日志过大
        if result.returncode:
            logging.getLogger(__name__).error("xavatar avatar generation failed: %s", result.stderr[-2500:])
            raise ImportError("xavatar 头像制作失败，请检查 Python 环境及 S3FD 权重")
        # 在临时目录查找生成的头像及脸框，先用 Avatar 校验素材完整性
        avatar = staging / "data" / "avatars" / identifier
        try:
            validate(avatar)
        except (OSError, ValueError) as error:
            raise ValueError("头像素材不完整，请使用全程正脸清晰可见的素材") from error
        # 写入名称文件后将完整头像目录重命名到正式素材库，对外发布已校验的结果
        (avatar / "name.txt").write_text(name, encoding="utf-8")
        avatar.rename(root / identifier)
    return {"id": identifier, "name": name}
