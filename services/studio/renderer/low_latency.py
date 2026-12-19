"""Optional dual-GPU streaming renderer for static 256×256 avatars."""

import asyncio
import logging
import os
from audioop import rms
from pathlib import Path

import aiohttp
import cv2
import numpy as np
import openvino as ov
from aiohttp import WSMsgType, web

from . import wav2lip_renderer as original
from .protocol import PAIR_HEADER, PCM_CHUNK_BYTES

LOG = logging.getLogger(__name__)
RAW_PREFIX = b"YUV1"
WIDTH, HEIGHT = 360, 640
STRIDE = 4
LOOKAHEAD = 5
EMIT_DELAY = 7
ZERO = bytes(PCM_CHUNK_BYTES)


def face_cuts(model):
    return [node for node in model.get_ordered_ops()
            if node.get_type_name() == "Concat"
            and "face_encoder_blocks" in node.input(1).get_source_output().get_node().friendly_name]


class CachedIntel:
    def __init__(self, path):
        core = ov.Core()
        model = core.read_model(path)
        model.reshape({model.input(0): [1, 1, 80, 16], model.input(1): [1, 6, 256, 256]})
        cuts = face_cuts(model)
        if not cuts:
            raise ValueError("Wav2Lip face encoder connections were not found")
        config = {"PERFORMANCE_HINT": "LATENCY", "NUM_STREAMS": "2",
                  "INFERENCE_PRECISION_HINT": ov.Type.f16}
        encoder = ov.Model([node.input(1).get_source_output() for node in cuts], [model.get_parameters()[1]])
        self.encoder = core.compile_model(encoder, "GPU", config)
        graph = model.clone()
        parameters = []
        for index, node in enumerate(face_cuts(graph)):
            port = node.input(1).get_source_output()
            parameter = ov.opset13.parameter(port.shape, port.element_type, name=f"cache_{index}")
            node.input(1).replace_source_output(parameter.output(0))
            parameters.append(parameter)
        decoder = ov.Model(graph.get_results(), [graph.get_parameters()[0], *parameters])
        self.decoder = core.compile_model(decoder, "GPU", config)

    def features(self, face):
        return [value.copy() for value in self.encoder.create_infer_request().infer([face]).values()]

    def infer(self, request, mel, features):
        output = request.infer([mel, *features], share_inputs=True)[0]
        return np.clip(output[0].transpose(1, 2, 0) * 255, 0, 255).astype(np.uint8)


class HybridRenderer(original.Renderer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.intel = CachedIntel(Path(os.environ.get("LOW_LATENCY_OV_MODEL", "/models/wav2lip-256-fp16.xml")))
        self.nvidia_url = os.environ.get("LOW_LATENCY_NVIDIA_URL", "http://nvidia:18090")
        self.intel_lock = asyncio.Lock()

    def features(self, window):
        mel = self.mel(window.ljust(original.WINDOW_CHUNKS * PCM_CHUNK_BYTES, b"\0"))[:1]
        last = min(15, int((LOOKAHEAD * 20 - 25) // 12.5) - 4)
        mel[:, :, :, last + 1:] = mel[:, :, :, last:last + 1]
        return mel

    async def stream(self, request, *, avatar=None):
        avatar = avatar if avatar is not None else self.avatar
        if len(avatar.indices) != 1:
            return await super().stream(request, avatar=avatar)
        full, (y1, y2, x1, x2), face = avatar.frame(0)
        face = np.ascontiguousarray(face[None])
        async with self.intel_lock:
            cached = await asyncio.to_thread(self.intel.features, face)
        inference = self.intel.decoder.create_infer_request()
        idle = cv2.resize(original.stream_frame(full), (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        ws = web.WebSocketResponse(max_msg_size=PCM_CHUNK_BYTES + 1, heartbeat=15)
        await ws.prepare(request)
        chunks = {index: ZERO for index in range(-original.LEFT, 0)}
        anchors = {}
        jobs = asyncio.Queue(maxsize=1)
        raw_frames = request.query.get("raw") == "1"
        received = sequence = 0
        last = idle
        stats = {"intel": 0, "nvidia": 0, "held": 0, "inserted": 0}

        def compose(prediction):
            canvas = full.copy()
            size = (x2 - x1, y2 - y1)
            patch = cv2.resize(prediction, size)
            canvas[y1:y2, x1:x2] = cv2.blendLinear(patch, full[y1:y2, x1:x2], *original.mouth_weights(*size))
            return cv2.resize(original.stream_frame(canvas), (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)

        async def worker(name, http):
            while True:
                index, window = await jobs.get()
                try:
                    mel = await asyncio.to_thread(self.features, window)
                    if name == "intel":
                        async with self.intel_lock:
                            prediction = await asyncio.to_thread(self.intel.infer, inference, mel, cached)
                    else:
                        async with http.post(self.nvidia_url + "/infer", data=mel.tobytes() + face.tobytes()) as response:
                            response.raise_for_status()
                            prediction = np.frombuffer(await response.read(), np.uint8).reshape(256, 256, 3)
                    picture = await asyncio.to_thread(compose, prediction)
                    if index >= sequence - 8:
                        anchors[index] = picture
                    stats[name] += 1
                except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError):
                    LOG.exception("%s low-latency inference failed", name)

        def pair(index):
            return chunks.get(index * 2, ZERO) + chunks.get(index * 2 + 1, ZERO)

        def picture_at(index, pcm):
            nonlocal last
            if rms(pcm, 2) < original.IDLE_RMS:
                last = idle
            elif index in anchors:
                last = anchors[index]
            else:
                past = sorted(key for key in anchors if key < index)
                future = sorted(key for key in anchors if key > index)
                if past and future:
                    a, b = past[-1], future[0]
                    alpha = (index - a) / (b - a)
                    last = cv2.addWeighted(anchors[a], 1 - alpha, anchors[b], alpha, 0)
                    stats["inserted"] += 1
                elif len(past) >= 2 and index - past[-1] <= 2:
                    a, b = past[-2:]
                    alpha = min(0.5, (index - b) / (b - a))
                    last = cv2.addWeighted(anchors[b], 1 + alpha, anchors[a], -alpha, 0)
                    stats["inserted"] += 1
                else:
                    stats["held"] += 1
            return last

        async def emit():
            nonlocal sequence
            pcm = pair(sequence)
            picture = picture_at(sequence, pcm)
            if raw_frames:
                yuv = cv2.cvtColor(picture, cv2.COLOR_BGR2YUV_I420)
                payload = RAW_PREFIX + yuv.tobytes()
            else:
                success, jpeg = await asyncio.to_thread(cv2.imencode, ".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 85])
                if not success:
                    raise ValueError("Cannot encode low-latency frame")
                payload = jpeg.tobytes()
            await ws.send_bytes(PAIR_HEADER.pack(sequence) + pcm + payload)
            sequence += 1
            for key in tuple(chunks):
                if key < sequence * 2 - original.LEFT:
                    del chunks[key]
            for key in tuple(anchors):
                if key < sequence - 8:
                    del anchors[key]

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as http:
            tasks = [asyncio.create_task(worker(name, http)) for name in ("intel", "nvidia")]
            try:
                async for message in ws:
                    if message.type == WSMsgType.TEXT and message.data == "end":
                        while sequence < received // 2:
                            await emit()
                        await ws.send_str("done")
                        break
                    if message.type != WSMsgType.BINARY or len(message.data) != PCM_CHUNK_BYTES:
                        await ws.close(code=1003)
                        break
                    chunks[received] = message.data
                    received += 1
                    anchor_chunk = received - (LOOKAHEAD - original.LEFT)
                    if anchor_chunk >= 0 and anchor_chunk % (2 * STRIDE) == 0:
                        anchor = anchor_chunk // 2
                        if rms(pair(anchor), 2) >= original.IDLE_RMS:
                            window = b"".join(chunks.get(key, ZERO) for key in
                                              range(anchor_chunk - original.LEFT, received))
                            if jobs.full():
                                jobs.get_nowait()
                            jobs.put_nowait((anchor, window))
                        else:
                            anchors[anchor] = idle
                    if received >= (sequence + EMIT_DELAY + 1) * 2:
                        await emit()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                LOG.info("Low-latency stream: %s", stats)
        return ws


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    original.Renderer = HybridRenderer
    original.main()
