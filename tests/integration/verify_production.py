"""使用真实 WebRTC 与固定 WAV 验证正式部署的分句路径、Opus FEC 和首帧延迟"""

import argparse
import asyncio
import copy
import json
import logging
import time
import wave
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiortc import (
    MediaStreamTrack, RTCBundlePolicy, RTCConfiguration, RTCPeerConnection,
    RTCRtpSender, RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError
from aiortc.rtp import RtpPacket, is_rtcp
from aiortc.sdp import SessionDescription

from studio.rtc.codec_policy import configure_audio_senders
from studio.rtc.opus_receive import opus_library
from av import AudioFrame

logging.basicConfig(level=logging.WARNING)


class Microphone(MediaStreamTrack):
    """持续发送静音，按测试轮次插入同一段真实录音"""

    kind = "audio"

    def __init__(self, path):
        super().__init__()
        with wave.open(str(path), "rb") as source:
            if source.getsampwidth() != 2 or source.getnchannels() != 1:
                raise ValueError("测试 WAV 必须为单声道 16 位 PCM")
            self.rate = source.getframerate()
            self.recording = source.readframes(source.getnframes())
        self.step = self.rate // 50
        self.pts = 0
        self.started = None
        self.position = len(self.recording)

    def play(self):
        self.position = 0

    async def recv(self):
        loop = asyncio.get_running_loop()
        if self.started is None:
            self.started = loop.time()
        await asyncio.sleep(max(0, self.started + self.pts / self.rate - loop.time()))
        raw = self.recording[self.position:self.position + self.step * 2]
        self.position += len(raw)
        frame = AudioFrame(format="s16", layout="mono", samples=self.step)
        frame.planes[0].update(raw.ljust(frame.planes[0].buffer_size, b"\0"))
        frame.sample_rate = self.rate
        frame.pts = self.pts
        frame.time_base = Fraction(1, self.rate)
        self.pts += self.step
        return frame


async def verify(args):
    pc = RTCPeerConnection(RTCConfiguration(
        iceServers=[], bundlePolicy=RTCBundlePolicy.MAX_BUNDLE,
    ))
    source = Microphone(args.input)
    sender = pc.addTrack(source)
    audio = next(t for t in pc.getTransceivers() if t.kind == "audio")
    audio.setCodecPreferences([
        c for c in RTCRtpSender.getCapabilities("audio").codecs
        if c.mimeType.lower() == "audio/opus"
    ])
    pc.addTransceiver("video", direction="recvonly")
    counts = {"audio": 0, "video": 0, "nonzero_audio": 0}
    wire = {"uplink_opus": 0, "uplink_lbrr": 0, "downlink_opus": 0, "downlink_lbrr": 0}
    tasks = []
    library = opus_library()
    sid = None
    rounds = []

    async def drain(track):
        try:
            while True:
                frame = await track.recv()
                counts[track.kind] += 1
                if track.kind == "audio" and any(bytes(frame.planes[0])[:frame.samples * 4]):
                    counts["nonzero_audio"] += 1
        except MediaStreamError:
            pass

    @pc.on("track")
    def received(track):
        tasks.append(asyncio.create_task(drain(track)))

    transport = sender.transport
    original_receive = transport._handle_rtp_data
    original_send = transport._send_rtp
    opus_pts = set()

    def observe(data, direction):
        if is_rtcp(data):
            return
        packet = RtpPacket.parse(data)
        if packet.payload_type not in opus_pts or not packet.payload:
            return
        wire[direction + "_opus"] += 1
        if library.opus_packet_has_lbrr(packet.payload, len(packet.payload)) == 1:
            wire[direction + "_lbrr"] += 1

    async def receive(data, arrival_time_ms):
        observe(data, "downlink")
        await original_receive(data, arrival_time_ms=arrival_time_ms)

    async def send(data):
        observe(data, "uplink")
        await original_send(data)

    transport._handle_rtp_data = receive
    transport._send_rtp = send

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
        async def request(path, method="GET", body=None):
            async with http.request(method, args.base + path, json=body) as response:
                response.raise_for_status()
                return await response.json()

        try:
            offer = SessionDescription.parse((await pc.createOffer()).sdp)
            for media in offer.media:
                if media.kind == "audio":
                    for codec in media.rtp.codecs:
                        if codec.mimeType.lower() == "audio/opus":
                            codec.parameters["useinbandfec"] = 1
                            opus_pts.add(codec.payloadType)
            await pc.setLocalDescription(RTCSessionDescription(str(offer), "offer"))
            configure_audio_senders(
                pc, pc.localDescription.sdp,
                SimpleNamespace(opus_fec=True, opus_packet_loss=10), "production-probe",
            )
            answer = await request("/api/rtc", "POST", {
                "type": "offer", "sdp": pc.localDescription.sdp, "auto": True,
                "uplink_loss": {"mode": "off"},
            })
            sid = answer["session"]
            parsed = SessionDescription.parse(answer["sdp"])
            negotiated = [
                codec for media in parsed.media if media.kind == "audio"
                for codec in media.rtp.codecs if codec.mimeType.lower() == "audio/opus"
            ]
            assert negotiated and str(negotiated[0].parameters.get("useinbandfec")) == "1"
            await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
            async with asyncio.timeout(30):
                while pc.connectionState != "connected":
                    if pc.connectionState in ("closed", "failed"):
                        raise RuntimeError("WebRTC 连接失败")
                    await asyncio.sleep(0.1)
            await asyncio.sleep(0.5)
            previous = None
            for index in range(args.rounds):
                before = dict(counts)
                source.play()
                deadline = time.monotonic() + 100
                result = {}
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.2)
                    result = await request("/api/sessions/" + sid + "/trace")
                    if result.get("turn") == previous:
                        continue
                    if result.get("status") in ("failed", "cancelled"):
                        raise RuntimeError(json.dumps(result, ensure_ascii=False))
                    if result.get("turn") and result.get("status") == "complete":
                        break
                else:
                    raise TimeoutError("对话轮次未完成")
                marks = {e["stage"]: e["ms"] for e in result["events"]}
                # 两条执行分支的顺序不同：分句分支先准备视频，再启动 LLM
                streaming_branch = marks["render.end"] <= marks["llm.start"]
                assert streaming_branch, "实际运行没有走分句流水分支"
                assert result["duration_ms"].get("after_voice_to_audio", 0) > 0
                assert counts["nonzero_audio"] > before["nonzero_audio"]
                assert counts["video"] > before["video"]
                row = {
                    "round": index + 1, "turn": result["turn"],
                    "duration_ms": result["duration_ms"],
                    "streaming_branch": streaming_branch,
                    "tts_started_before_llm_end": marks["tts.start"] < marks["llm.end"],
                    "first_audio_before_llm_end": marks["media.audio_first_frame"] < marks["llm.end"],
                    "received_frames": {k: counts[k] - before[k] for k in counts},
                    "trace": result,
                }
                rounds.append(row)
                previous = result["turn"]
                print(json.dumps({k: v for k, v in row.items() if k != "trace"},
                                 ensure_ascii=False), flush=True)
                await asyncio.sleep(0.6)
            assert wire["downlink_lbrr"] > 0, "下行没有观察到真实 Opus LBRR"
            assert wire["uplink_lbrr"] > 0, "测试上行没有生成真实 Opus LBRR"
            report = {
                "base": args.base, "session": sid, "input": str(args.input),
                "model": "qwen2.5-0.5b-instruct", "weaknet": "off",
                "opus_fec_answer": negotiated[0].parameters,
                "wire_counts": wire, "rounds": rounds,
                "measurement": "server input.last_voice to media.audio_first_frame, not speaker playback",
            }
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
            print("FEC_WIRE_COUNTS " + json.dumps(wire), flush=True)
        finally:
            source.stop()
            await pc.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if sid:
                await request("/api/sessions/" + sid, "DELETE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:29401")
    parser.add_argument("--input", type=Path, default=Path("/tests/fixtures/smoke-input.wav"))
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--output", type=Path, default=Path("/results/production-verification.json"))
    asyncio.run(verify(parser.parse_args()))
