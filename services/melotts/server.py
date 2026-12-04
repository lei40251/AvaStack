import asyncio
import os
from pathlib import Path
from threading import Lock

import av
import numpy as np
import sherpa_onnx
from aiohttp import web

RATE = 22050
MODEL = Path("/models/melotts")
SPEAKER = "ZH"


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

    def synthesize(text):
        with generate_lock:
            output = model.generate(text, sid=0, speed=1.0)
        samples = np.asarray(output.samples, dtype=np.float32).reshape(1, -1)
        if not samples.size or not np.isfinite(samples).all() or samples.size > output.sample_rate * 15:
            raise ValueError("Invalid MeloTTS output")
        frame = av.AudioFrame.from_ndarray(samples, format="flt", layout="mono")
        frame.sample_rate = output.sample_rate
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        frames = resampler.resample(frame) + resampler.resample(None)
        return b"".join(bytes(frame.planes[0])[:frame.samples * 2] for frame in frames)

    async def health(_):
        return web.json_response({"ready": True, "engine": "melotts", "sample_rate": RATE})

    async def inference(request):
        form = await request.post()
        text = form.get("tts_text")
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 240 or form.get("spk_id") != SPEAKER:
            raise web.HTTPBadRequest(text="Provide up to 240 characters and spk_id=ZH")
        try:
            pcm = await asyncio.to_thread(synthesize, text.strip())
        except ValueError as exc:
            raise web.HTTPUnprocessableEntity(text="Unable to synthesize the requested audio") from exc
        return web.Response(body=pcm, content_type="application/octet-stream")

    app = web.Application(client_max_size=16 * 1024)
    app.add_routes([web.get("/healthz", health), web.post("/inference_sft", inference)])
    return app


if __name__ == "__main__":
    web.run_app(create_app(load_model()), host="0.0.0.0", port=50000)
