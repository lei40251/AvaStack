# 三种 TTS 引擎共享的 HTTP 协议和音频转换层
# 推理接口接收 tts_text/spk_id 表单，统一返回 22050 Hz、单声道、16 位小端裸 PCM
import asyncio

import av
from aiohttp import web

RATE = 22050
MAX_TEXT_CHARS = 240


def to_pcm(samples, source_rate):
    """将单声道 float32 样本转换为 22050 Hz 的 s16le PCM。"""
    frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="flt", layout="mono")
    frame.sample_rate = source_rate
    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    frames = resampler.resample(frame) + resampler.resample(None)
    return b"".join(bytes(item.planes[0])[:item.samples * 2] for item in frames)


def create_tts_app(synthesize, *, engine, speakers, speaker_help, synthesis_errors=(ValueError,),
                   **health_fields):
    """提供共用的表单接口，各引擎负责模型配置和音频限制。"""
    # 返回当前 HTTP 服务的就绪信息，供容器健康检查使用
    async def health(_):
        return web.json_response({"ready": True, "engine": engine, "sample_rate": RATE, **health_fields})

    # 校验表单文本长度及音色，再将同步推理放到工作线程中执行
    async def inference(request):
        form = await request.post()
        value = form.get("tts_text")
        speaker = form.get("spk_id")
        text = value.strip() if isinstance(value, str) else ""
        if not 0 < len(text) <= MAX_TEXT_CHARS or not isinstance(speaker, str) or speaker not in speakers:
            raise web.HTTPBadRequest(text=f"Provide up to {MAX_TEXT_CHARS} characters and {speaker_help}")
        try:
            pcm = await asyncio.to_thread(synthesize, text)
        except synthesis_errors as exc:
            raise web.HTTPUnprocessableEntity(text="Unable to synthesize the requested audio") from exc
        return web.Response(body=pcm, content_type="application/octet-stream")

    app = web.Application(client_max_size=16 * 1024)
    app.add_routes([web.get("/healthz", health), web.post("/inference_sft", inference)])
    return app
