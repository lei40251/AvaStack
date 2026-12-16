"""验证真实 Wav2Lip 会话级待机、口型帧对和自动插话。"""

import argparse
import asyncio
import json
from audioop import add, mul
from collections import deque
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import ClientSession, ClientTimeout, web
from aiohttp.test_utils import TestServer
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioResampler

from smoke_demo import Input
from studio.__main__ import create_app
from studio.config import Settings


class EchoInput(Input):
    """把解码后的回传音频混回麦克风，模拟延时、衰减和近距离反射。"""

    def __init__(self, path, gain):
        super().__init__(path)
        self.gain = gain
        self.resampler = AudioResampler(format="s16", layout="mono", rate=self.rate)
        self.pending = bytearray(self.step * 2 * 8)
        self.reflection = bytes(round(self.rate * 0.006) * 2)

    def hear(self, frame):
        for output in self.resampler.resample(frame):
            pcm = bytes(output.planes[0])[:output.samples * 2]
            reflected = self.reflection + pcm
            self.reflection = reflected[len(pcm):]
            self.pending.extend(add(mul(pcm, 2, self.gain), mul(reflected[:len(pcm)], 2, self.gain / 5), 2))

    async def recv(self):
        frame = await super().recv()
        size = frame.samples * 2
        speaker = bytes(self.pending[:size]).ljust(size, b"\0")
        del self.pending[:size]
        pcm = add(bytes(frame.planes[0])[:size], speaker, 2)
        frame.planes[0].update(pcm.ljust(frame.planes[0].buffer_size, b"\0"))
        return frame


async def verify(base, *, loopback=False, loopback_gain=0.25, tts_engine=None, check_barge_in=True):
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
    tasks = []
    video = deque(maxlen=40)
    voiced_frames = 0
    fixture = Path(__file__).resolve().parents[1] / "fixtures/smoke-input.wav"
    source = EchoInput(fixture, loopback_gain) if loopback else Input(fixture)
    source.next_start = source.rate * 120

    async def drain(track):
        nonlocal voiced_frames
        while True:
            frame = await track.recv()
            if track.kind == "video":
                thumbnail = frame.reformat(width=96, height=96, format="gray")
                plane = thumbnail.planes[0]
                pixels = bytes(plane)
                video.append(hash(b"".join(pixels[y:y + thumbnail.width]
                                          for y in range(0, len(pixels), plane.line_size))))
            else:
                if loopback:
                    source.hear(frame)
                if max(map(abs, memoryview(frame.planes[0]).cast("h"))) > 300:
                    voiced_frames += 1

    @pc.on("track")
    def on_track(track):
        tasks.append(asyncio.create_task(drain(track)))

    pc.addTrack(source)
    pc.addTransceiver("video", direction="recvonly")
    async with ClientSession(base_url=base, timeout=ClientTimeout(total=10)) as http:
        async def get(path):
            async with http.get(path) as response:
                response.raise_for_status()
                return await response.json(content_type=None)

        async def wait_for(predicate):
            async with asyncio.timeout(30):
                while True:
                    row = await get(session + "/trace")
                    assert row.get("status") != "failed", row
                    if predicate(row):
                        return row
                    await asyncio.sleep(0.07)

        async def check_idle():
            video.clear()
            start = voiced_frames
            await asyncio.sleep(0.65)
            unique = len(set(video))
            assert unique >= 4 and voiced_frames == start, (unique, voiced_frames - start)
            return unique

        session = None
        try:
            await pc.setLocalDescription(await pc.createOffer())
            offer = pc.localDescription
            body = {"type": offer.type, "sdp": offer.sdp, "auto": True}
            if tts_engine is not None:
                body["tts_engine"] = tts_engine
            async with http.post("/api/rtc", json=body) as response:
                response.raise_for_status()
                answer = await response.json()
            session = "/api/sessions/" + answer["session"]
            assert answer["tts_engine"] == (tts_engine or "melo"), answer.get("tts_engine")
            await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], answer["type"]))
            async with asyncio.timeout(10):
                while len(video) < 18:
                    await asyncio.sleep(0.05)
            initial_idle = await check_idle()

            source.repeat()
            baseline = await wait_for(lambda row: row.get("status") == "complete" and not row["busy"])
            assert voiced_frames > 0
            baseline_turns = await get(session + "/turns")
            assert len(baseline_turns) == 1, baseline_turns
            if loopback:
                await asyncio.sleep(1.6)
                after_echo = await get(session + "/trace")
                assert after_echo["turn"] == baseline["turn"], after_echo
                assert after_echo["echo_suppressed_frames"] > 0, after_echo
                turns_after_echo = await get(session + "/turns")
                assert len(turns_after_echo) == 1, turns_after_echo
            if not check_barge_in:
                return {"tts_engine": answer["tts_engine"], "initial_idle_frames": initial_idle,
                        "audible_frames": voiced_frames, "reply": baseline["status"]}
            source.repeat()
            playing = await wait_for(lambda row: row.get("turn") != baseline["turn"] and any(
                event["stage"] == "media.audio_first_voiced_pair" for event in row.get("events", [])))
            assert playing["status"] == "playing", playing
            source.next_start = source.pts + 3 * source.step
            listening = await wait_for(lambda row: row.get("turn") != playing["turn"] and row.get("status") == "recording")
            await asyncio.sleep(0.36)
            interrupted_idle = await check_idle()
            interrupted = await get(f"{session}/turns/{playing['turn']}")
            assert interrupted["status"] == "cancelled"
            assert any(event["stage"] == "reply.interrupted" for event in interrupted["events"])

            final = await wait_for(lambda row: row.get("turn") == listening["turn"] and row.get("status") == "complete"
                                   and not row["busy"])
            def words(text):
                return "".join(char for char in text if char.isalnum())

            assert words(final["asr_preview"]) == words(baseline["asr_preview"]), (baseline["asr_preview"], final["asr_preview"])
            assert sum(event["stage"] == "llm.start" for event in final["events"]) == 1
            assert len(await get(session + "/turns")) == 3
            markers = {event["stage"]: event["ms"] for event in final["events"]}
            av_offset = round(markers["media.video_first_voiced_pair"] - markers["media.audio_first_voiced_pair"], 2)
            assert abs(av_offset) < 100, av_offset
            result = {"initial_idle_frames": initial_idle, "interrupted_idle_frames": interrupted_idle,
                      "interruption": interrupted["status"], "transcript": final["asr_preview"],
                      "submissions": 1, "paired_av_offset_ms": av_offset}
            if loopback:
                result["echo_suppressed_frames"] = final["echo_suppressed_frames"]
            return result
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await asyncio.wait_for(pc.close(), 5)
            finally:
                if session:
                    async with http.delete(session) as response:
                        response.raise_for_status()


async def main(args):
    from studio.renderer.wav2lip_renderer import Renderer

    renderer = Renderer(args.model, args.avatar)
    app = web.Application()
    connections = 0
    disconnected = asyncio.Event()

    async def stream(request):
        nonlocal connections
        connections += 1
        try:
            return await renderer.stream(request)
        finally:
            disconnected.set()

    app.router.add_get("/stream", stream)
    with TemporaryDirectory() as directory:
        async with TestServer(app) as backend:
            settings = replace(Settings.load(), direct_render_url=str(backend.make_url("/stream")),
                               render_reply_streaming=True, asr_session_streaming=True, data_dir=Path(directory))
            async with TestServer(create_app(settings)) as studio:
                result = await verify(studio.make_url(""), loopback=args.loopback, loopback_gain=args.loopback_gain)
                await asyncio.wait_for(disconnected.wait(), 5)
            assert connections == 1, connections
            print(json.dumps({**result, "renderer_connections": connections}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("avatar", type=Path)
    parser.add_argument("--loopback", action="store_true", help="将回传播报与麦克风夹具混合，验证外放回声路径")
    parser.add_argument("--loopback-gain", type=float, default=0.25)
    asyncio.run(main(parser.parse_args()))
