# Kokoro 中文 TTS 服务：从挂载目录离线加载模型和音色
# 用进程内锁串行推理，合并句段、检查时长与有限值，并归一化后转换为共享 PCM 格式
import os
from pathlib import Path
from threading import Lock

import numpy as np
import torch
from aiohttp import web
from kokoro import KModel, KPipeline

from tts_common import create_tts_app, to_pcm

SOURCE_RATE = 24000
MAX_AUDIO_SECONDS = 60
MODEL = Path(os.getenv("KOKORO_MODEL_DIR", "/models/kokoro"))
VOICE = os.getenv("KOKORO_VOICE", "zf_001")
VOICE_PATH = str(MODEL / "voices" / f"{VOICE}.pt")
THREADS = int(os.getenv("KOKORO_THREADS", "4"))
SPEAKERS = {"ZH", VOICE}


# 从当前服务配置的本地目录初始化模型，供后续请求复用
def load_model():
    os.environ["HF_HUB_OFFLINE"] = "1"
    torch.set_num_threads(THREADS)
    config = MODEL / "config.json"
    model = MODEL / "kokoro-v1_1-zh.pth"
    return KPipeline(
        lang_code="z",
        repo_id="hexgrad/Kokoro-82M-v1.1-zh",
        model=KModel(config=str(config), model=str(model)),
    )


# 校验 Kokoro 波形，做峰值归一化后转成共享采样率的 PCM
def resample(audio):
    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim != 1 or not samples.size or not np.isfinite(samples).all():
        raise ValueError("Invalid Kokoro audio")
    peak = np.max(np.abs(samples))
    if peak > 0:
        samples = samples / peak * 0.95
    return to_pcm(samples, SOURCE_RATE)


def create_app(pipeline):
    """合并 Kokoro 生成的句段，再统一重采样为 Studio 使用的 PCM。"""
    generate_lock = Lock()

    # 在引擎锁内生成音频，并按服务约定校验和转换输出
    def synthesize(text):
        chunks = []
        sample_count = 0
        with generate_lock:
            for _grapheme, _phoneme, audio in pipeline(text, voice=VOICE_PATH, speed=1.0, split_pattern=r"[。！？!?；;]|\n+"):
                chunk = np.asarray(audio, dtype=np.float32)
                sample_count += chunk.size
                if sample_count > SOURCE_RATE * MAX_AUDIO_SECONDS:
                    raise ValueError("Kokoro output too long")
                chunks.append(chunk)
        if not chunks:
            raise ValueError("Empty Kokoro output")
        return resample(np.concatenate(chunks))

    return create_tts_app(
        synthesize, engine="kokoro-82m-v1.1-zh", speakers=SPEAKERS,
        speaker_help=f"spk_id in {sorted(SPEAKERS)}", synthesis_errors=(ValueError, RuntimeError),
        voice=VOICE,
    )


if __name__ == "__main__":
    web.run_app(create_app(load_model()), host="0.0.0.0", port=50000)
