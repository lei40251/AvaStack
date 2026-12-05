# MOSS-TTS Nano ONNX 服务，使用内置音色生成临时 WAV
# 模型调用由锁保护；请求无论成功或失败都会清理对应 WAV，HTTP 返回统一格式的裸 PCM
import os
import sys
import uuid
import wave
from pathlib import Path
from threading import Lock

import numpy as np
from aiohttp import web

from tts_common import RATE, create_tts_app, to_pcm

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "runtime"))

from onnx_tts_runtime import OnnxTtsRuntime  # noqa: E402

MODEL_ROOT = Path(os.getenv("MOSS_MODEL_DIR", "/models/mosstts"))
VOICE = os.getenv("MOSS_VOICE", "Junhao")
THREADS = int(os.getenv("MOSS_THREADS", "4"))
SAMPLE_MODE = os.getenv("MOSS_SAMPLE_MODE", "fixed")
STREAMING = os.getenv("MOSS_STREAMING", "1") == "1"
TEMP_DIR = Path(os.getenv("MOSS_TEMP_DIR", "/tmp/moss-tts"))
SPEAKERS = {"ZH", VOICE}


# 从当前服务配置的本地目录初始化模型，供后续请求复用
def load_model():
    if not MODEL_ROOT.exists():
        raise RuntimeError(f"MOSS model directory not found: {MODEL_ROOT}")
    return OnnxTtsRuntime(
        model_dir=MODEL_ROOT,
        thread_count=THREADS,
        max_new_frames=375,
        do_sample=True,
        sample_mode=SAMPLE_MODE,
        execution_provider="cpu",
        output_dir=TEMP_DIR,
    )


# 检查 WAV 位深和声道，混合为单声道并限制转换后的输出时长
def pcm_from_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        channels = source.getnchannels()
        width = source.getsampwidth()
        rate = source.getframerate()
        raw = source.readframes(source.getnframes())
    if width != 2 or channels not in (1, 2):
        raise ValueError("Unsupported MOSS audio format")
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    samples = samples.reshape(-1, channels)
    mono = samples.mean(axis=1) if channels == 2 else samples[:, 0]
    pcm = to_pcm(mono, rate)
    if not pcm or len(pcm) > RATE * 2 * 15:
        raise ValueError("Invalid MOSS audio length")
    return pcm


def create_app(runtime):
    """将 MOSS 内置音色生成的临时 WAV 转为 Studio 使用的 PCM。"""
    generate_lock = Lock()
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    # 在引擎锁内生成音频，并按服务约定校验和转换输出
    def synthesize(text):
        output = TEMP_DIR / f"{uuid.uuid4().hex}.wav"
        try:
            with generate_lock:
                runtime.synthesize(
                    text=text,
                    voice=VOICE,
                    prompt_audio_path=None,
                    output_audio_path=output,
                    sample_mode=SAMPLE_MODE,
                    do_sample=True,
                    streaming=STREAMING,
                    max_new_frames=375,
                    enable_wetext=False,
                    enable_normalize_tts_text=True,
                )
            return pcm_from_wav(output)
        finally:
            output.unlink(missing_ok=True)

    return create_tts_app(
        synthesize, engine="mosstts-nano-onnx", speakers=SPEAKERS,
        speaker_help=f"spk_id in {sorted(SPEAKERS)}", synthesis_errors=(ValueError, RuntimeError),
        voice=VOICE, sample_mode=SAMPLE_MODE,
    )


if __name__ == "__main__":
    web.run_app(create_app(load_model()), host="0.0.0.0", port=50000)
