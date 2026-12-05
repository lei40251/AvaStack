# MeloTTS 的 sherpa-onnx CPU 服务
# 使用挂载的 VITS、词典和 FST 规则；串行生成音频，校验输出后重采样为共享 PCM 格式
import os
from pathlib import Path
from threading import Lock

import numpy as np
import sherpa_onnx
from aiohttp import web

from tts_common import create_tts_app, to_pcm

MODEL = Path("/models/melotts")
SPEAKER = "ZH"


# 从当前服务配置的本地目录初始化模型，供后续请求复用
def load_model():
    vits = sherpa_onnx.OfflineTtsVitsModelConfig(
        model=str(MODEL / "model.onnx"),
        lexicon=str(MODEL / "lexicon.txt"),
        tokens=str(MODEL / "tokens.txt"),
        dict_dir=str(MODEL / "dict"),
    )
    config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=vits, num_threads=int(os.environ.get("MELOTTS_THREADS", "4")), provider="cpu"
        ),
        rule_fsts=",".join(str(MODEL / rule) for rule in ("phone.fst", "number.fst", "date.fst")),
    )
    if not config.validate():
        raise RuntimeError("Invalid MeloTTS model configuration")
    return sherpa_onnx.OfflineTts(config)


def create_app(model):
    """通过共享 TTS 接口提供 MeloTTS 中文音色，输出 22050 Hz PCM。"""
    generate_lock = Lock()

    # 在引擎锁内生成音频，并按服务约定校验和转换输出
    def synthesize(text):
        with generate_lock:
            output = model.generate(text, sid=0, speed=1.0)
        samples = np.asarray(output.samples, dtype=np.float32)
        if not samples.size or not np.isfinite(samples).all() or samples.size > output.sample_rate * 15:
            raise ValueError("Invalid MeloTTS output")
        return to_pcm(samples, output.sample_rate)

    return create_tts_app(
        synthesize, engine="melotts", speakers={SPEAKER}, speaker_help=f"spk_id={SPEAKER}",
    )


if __name__ == "__main__":
    web.run_app(create_app(load_model()), host="0.0.0.0", port=50000)
