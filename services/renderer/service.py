# 已授权 Wav2Lip 运行时的 HTTP 适配服务
# 检查 WAV 格式和请求大小，以单任务锁限制推理；每次渲染隔离临时目录，超时后终止整个子进程组
"""HTTP front end for an authorized Wav2Lip runtime."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn

MAX_WAV_BYTES = 2_000_000
MAX_VIDEO_BYTES = 32 * 1024 * 1024
WORKER = threading.Lock()
SCRIPT = Path(os.environ.get("WAV2LIP_SCRIPT", "/opt/wav2lip/inference.py"))
CHECKPOINT = Path(os.environ.get("WAV2LIP_CHECKPOINT", "/models/model.pth"))
FACE = Path(os.environ.get("WAV2LIP_FACE", "/assets/avatar.png"))


# 确认脚本、模型、形象素材和 ffmpeg 均可用
def ready():
    return all(path.is_file() for path in (SCRIPT, CHECKPOINT, FACE)) and bool(shutil.which("ffmpeg"))


# 以独立请求线程处理 HTTP，实际渲染并发另由全局工作锁限制
class RenderServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


# 处理服务专用 HTTP 路由，并统一封装请求校验与响应写入
class Handler(BaseHTTPRequestHandler):
    # 以统一 JSON 格式返回渲染服务的状态或错误
    def finish_json(self, code, value):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # 处理健康检查路由，对其他路径返回未找到
    def do_GET(self):
        if self.path != "/healthz":
            return self.finish_json(404, {"error": "not_found"})
        available = ready()
        self.finish_json(200 if available else 503, {"ready": available})

    # 校验推理请求及资源限制，获取工作锁后处理并确保释放
    def do_POST(self):
        self.connection.settimeout(10)
        if self.path != "/render":
            return self.finish_json(404, {"error": "not_found"})
        if self.headers.get_content_type() != "audio/wav":
            return self.finish_json(415, {"error": "expected_wav"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.finish_json(400, {"error": "invalid_length"})
        if not 44 <= length <= MAX_WAV_BYTES:
            return self.finish_json(413, {"error": "invalid_audio_size"})
        if not ready() or not WORKER.acquire(blocking=False):
            return self.finish_json(503, {"error": "renderer_unavailable"})
        try:
            self.render(self.rfile.read(length))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        finally:
            WORKER.release()

    # 校验收到的 WAV，在隔离目录运行 Wav2Lip，并将结果 MP4 写回响应
    def render(self, data):
        # 每个请求用独立的临时目录，退出时一并清理 WAV 和 MP4。
        with tempfile.TemporaryDirectory(prefix="studio-render-") as folder:
            work = Path(folder)
            (work / "temp").mkdir()
            audio, video = work / "audio.wav", work / "video.mp4"
            audio.write_bytes(data)
            try:
                with wave.open(str(audio), "rb") as wav:
                    if (wav.getsampwidth() != 2 or wav.getnchannels() != 1
                            or not 0 < wav.getnframes() <= wav.getframerate() * 15):
                        return self.finish_json(422, {"error": "invalid_pcm"})
            except (wave.Error, EOFError):
                return self.finish_json(422, {"error": "invalid_wav"})

            command = [sys.executable, str(SCRIPT), "--checkpoint_path", str(CHECKPOINT),
                       "--face", str(FACE), "--audio", str(audio), "--outfile", str(video), "--fps", "25"]
            try:
                with subprocess.Popen(command, cwd=folder, start_new_session=True) as process:
                    try:
                        exit_code = process.wait(timeout=60)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                        return self.finish_json(504, {"error": "render_timeout"})
            except OSError:
                return self.finish_json(503, {"error": "runtime_start_failed"})
            if exit_code or not video.is_file() or not 0 < video.stat().st_size <= MAX_VIDEO_BYTES:
                return self.finish_json(502, {"error": "render_failed"})
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(video.stat().st_size))
            self.end_headers()
            with video.open("rb") as stream:
                shutil.copyfileobj(stream, self.wfile)


if __name__ == "__main__":
    RenderServer(("0.0.0.0", 8080), Handler).serve_forever()
