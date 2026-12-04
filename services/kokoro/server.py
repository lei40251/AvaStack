import asyncio
import os
from pathlib import Path
from threading import Lock

import av
import numpy as np
import torch
from aiohttp import web
from kokoro import KModel, KPipeline

RATE = 22050
SOURCE_RATE = 24000
MAX_AUDIO_SECONDS = 60
MODEL = Path(os.getenv("KOKORO_MODEL_DIR", "/models/kokoro"))
VOICE = os.getenv("KOKORO_VOICE", "zf_001")
VOICE_PATH = str(MODEL / "voices" / f"{VOICE}.pt")
THREADS = int(os.getenv("KOKORO_THREADS", "4"))
SPEAKERS = {"ZH", VOICE}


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


def resample(audio):
    samples = np.asarray(audio, dtype=np.float32)
    if samples.ndim != 1 or not samples.size or not np.isfinite(samples).all():
        raise ValueError("Invalid Kokoro audio")
    if np.max(np.abs(samples)) > 0:
        samples = samples / np.max(np.abs(samples)) * 0.95
    frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate = SOURCE_RATE
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    frames = resampler.resample(frame) + resampler.resample(None)
    return b"".join(bytes(item.planes[0])[: item.samples * 2] for item in frames)


def create_app(pipeline):
    """合并 Kokoro 生成的句段，再统一重采样为 Studio 使用的 PCM。"""
    generate_lock = Lock()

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

    async def health(_):
        return web.json_response({"ready": True, "engine": "kokoro-82m-v1.1-zh", "sample_rate": RATE, "voice": VOICE})

    async def inference(request):
        form = await request.post()
        text = form.get("tts_text")
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 240 or form.get("spk_id") not in SPEAKERS:
            raise web.HTTPBadRequest(text=f"Provide up to 240 characters and spk_id in {sorted(SPEAKERS)}")
        try:
            pcm = await asyncio.to_thread(synthesize, text.strip())
        except (ValueError, RuntimeError) as exc:
            raise web.HTTPUnprocessableEntity(text="Unable to synthesize the requested audio") from exc
        return web.Response(body=pcm, content_type="application/octet-stream")

    app = web.Application(client_max_size=16 * 1024)
    app.add_routes([web.get("/healthz", health), web.post("/inference_sft", inference)])
    return app


if __name__ == "__main__":
    web.run_app(create_app(load_model()), host="0.0.0.0", port=50000)
