"""将 Demo 上传的照片和短视频转换为 Wav2Lip 头像素材。"""

import io
import logging
import os
import subprocess
import sys
import tempfile
from contextlib import closing
from itertools import chain
from pathlib import Path
from uuid import uuid4

import av
import cv2
import numpy as np

FPS = 25
MAX_SECONDS = 10
MAX_PIXELS = 3840 * 2160
VIDEO_FORMATS = {".mp4": "mov", ".mov": "mov", ".webm": "matroska"}
PHOTO_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
XAVATAR_DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "xavatar"
XAVATAR_GENERATE = (
    "import sys\n"
    "from avatars.wav2lip.genavatar_ext import generate_avatar\n"
    "kind, filename, avatar_id = sys.argv[1:]\n"
    "generate_avatar(avatar_id=avatar_id, img_size=256, face_det_batch_size=4, **{kind: filename})\n"
)


def source_frames(data, suffix):
    if suffix in PHOTO_FORMATS:
        from PIL import Image, ImageOps

        try:
            with Image.open(io.BytesIO(data), formats=[PHOTO_FORMATS[suffix]]) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("照片像素数不能超过 830 万")
                rgb = np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
                yield cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError("无法读取照片") from error
        return

    with av.open(io.BytesIO(data), format=VIDEO_FORMATS[suffix]) as video:
        if not video.streams.video:
            raise ValueError("文件中没有视频轨道")
        stream = video.streams.video[0]
        duration = float(stream.duration * stream.time_base) if stream.duration and stream.time_base else None
        if duration is not None and duration > MAX_SECONDS:
            raise ValueError(f"视频不能超过 {MAX_SECONDS} 秒")
        if stream.width * stream.height > MAX_PIXELS:
            raise ValueError("视频每帧像素数不能超过 830 万")
        # 按时间戳选帧，低帧率素材也保持原有动作速度。
        fps = float(stream.average_rate or FPS)
        start = 0
        previous = None
        ticks = 0
        for index, frame in enumerate(video.decode(stream)):
            timestamp = frame.time if frame.time is not None else index / fps
            if index == 0:
                start = timestamp
            elapsed = timestamp - start
            if elapsed >= MAX_SECONDS or index >= MAX_SECONDS * 120:
                raise ValueError(f"只支持 {MAX_SECONDS} 秒以内、最高 120 fps 的视频")
            if frame.width * frame.height > MAX_PIXELS:
                raise ValueError("视频每帧像素数不能超过 830 万")
            while previous is not None and ticks / FPS < elapsed:
                yield video_image(previous)
                ticks += 1
            previous = frame
        if previous is not None:
            end = duration if duration is not None else min(MAX_SECONDS, elapsed + 1 / fps)
            while ticks / FPS < end:
                yield video_image(previous)
                ticks += 1


def video_image(frame):
    image = frame.to_ndarray(format="bgr24")
    return np.ascontiguousarray(np.rot90(image, round(getattr(frame, "rotation", 0) / 90)))


def fit_frame(frame, max_edge):
    height, width = frame.shape[:2]
    scale = min(1, max_edge / max(height, width))
    size = (max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2))
    return frame if size == (width, height) else cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def normalize_input(staging, data, suffix):
    """验证上传内容，向 xavatar 提供已校正方向的照片或 25 fps 视频。"""
    with closing(source_frames(data, suffix)) as frames:
        if suffix in PHOTO_FORMATS:
            path = staging / "input.png"
            frame = fit_frame(next(frames), 1280)
            ok, image = cv2.imencode(".png", frame)
            if not ok:
                raise ValueError("无法编码照片")
            path.write_bytes(image.tobytes())
            return "image_path", path.name

        path = staging / "input.mp4"
        source = next(frames, None)
        if source is None:
            raise ValueError("素材中没有可用画面")
        first = fit_frame(source, 960)
        with av.open(str(path), "w") as video:
            stream = video.add_stream("libx264", rate=FPS, options={"preset": "ultrafast", "crf": "15"})
            stream.height, stream.width = first.shape[:2]
            stream.pix_fmt = "yuv420p"
            for frame in chain((first,), (fit_frame(frame, 960) for frame in frames)):
                if frame.shape != first.shape:
                    raise ValueError("视频各帧的尺寸必须一致")
                for packet in stream.encode(av.VideoFrame.from_ndarray(frame, format="bgr24")):
                    video.mux(packet)
            for packet in stream.encode():
                video.mux(packet)
        return "video_path", path.name


def create_avatar(root, name, data, suffix, *, xavatar_root, python, validate):
    """调用原 xavatar 生成函数，校验完整素材后再发布。"""
    xavatar_root = xavatar_root.resolve()
    if not (xavatar_root / "avatars/wav2lip/genavatar_ext.py").is_file():
        raise ImportError("请通过 --xavatar-root 指定包含原头像生成脚本的 xavatar 目录")
    identifier = uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".avatar-", dir=root) as staging:
        staging = Path(staging).resolve()
        try:
            media_arg, filename = normalize_input(staging, data, suffix)
        except av.FFmpegError as error:
            raise ValueError("无法解码或转换视频") from error
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(xavatar_root), env.get("PYTHONPATH"))))
        env.setdefault("OMP_NUM_THREADS", "4")
        env.setdefault("MKL_NUM_THREADS", "4")
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            result = subprocess.run(
                [str(python or sys.executable), "-c", XAVATAR_GENERATE, media_arg, filename, identifier],
                cwd=staging, env=env, check=False, capture_output=True, encoding="utf-8", errors="replace", timeout=300,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as error:
            raise ImportError("请通过 --xavatar-python 指定可运行 xavatar 的 Python 环境") from error
        except subprocess.TimeoutExpired as error:
            raise ValueError("制作头像超时，请用更短的素材重试") from error
        if result.returncode:
            logging.getLogger(__name__).error("xavatar avatar generation failed: %s", result.stderr[-2500:])
            raise ImportError("xavatar 头像制作失败，请检查 Python 环境及 S3FD 权重")
        avatar = staging / "data" / "avatars" / identifier
        try:
            validate(avatar)
        except (OSError, ValueError) as error:
            raise ValueError("头像素材不完整，请使用全程正脸清晰可见的素材") from error
        (avatar / "name.txt").write_text(name, encoding="utf-8")
        avatar.rename(root / identifier)
    return {"id": identifier, "name": name}
