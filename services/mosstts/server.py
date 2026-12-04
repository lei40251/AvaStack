import asyncio
import os
import sys
import uuid
import wave
from pathlib import Path
from threading import Lock

import av
import numpy as np
from aiohttp import web

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "runtime"))

from onnx_tts_runtime import OnnxTtsRuntime  # noqa: E402

RATE = 22050
MODEL_ROOT = Path(os.getenv("MOSS_MODEL_DIR", "/models/mosstts"))
VOICE = os.getenv("MOSS_VOICE", "Junhao")
THREADS = int(os.getenv("MOSS_THREADS", "4"))
SAMPLE_MODE = os.getenv("MOSS_SAMPLE_MODE", "fixed")
STREAMING = os.getenv("MOSS_STREAMING", "1") == "1"
TEMP_DIR = Path(os.getenv("MOSS_TEMP_DIR", "/tmp/moss-tts"))
SPEAKERS = {"ZH", VOICE}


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
    frame = av.AudioFrame.from_ndarray(mono.reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate = rate
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    frames = resampler.resample(frame) + resampler.resample(None)
    pcm = b"".join(bytes(item.planes[0])[: item.samples * 2] for item in frames)
    if not pcm or len(pcm) > RATE * 2 * 15:
        raise ValueError("Invalid MOSS audio length")
    return pcm


def create_app(runtime):
    """将 MOSS 内置音色生成的临时 WAV 转为 Studio 使用的 PCM。"""
    generate_lock = Lock()
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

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

    async def health(_):
        return web.json_response(
            {
                "ready": True,
                "engine": "mosstts-nano-onnx",
                "sample_rate": RATE,
                "voice": VOICE,
                "sample_mode": SAMPLE_MODE,
            }
        )

    async def inference(request):
        form = await request.post()
        text = form.get("tts_text")
        speaker = form.get("spk_id")
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 240 or speaker not in SPEAKERS:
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
