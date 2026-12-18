"""用同一录音重复驱动 Windows 原生 Renderer → Studio → WebRTC。"""

import argparse
import asyncio
import json
import logging
import os
import statistics
import tempfile
import time
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import aiohttp
import av
from aiohttp.test_utils import TestServer
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.codecs.h264 import H264Encoder
from aiortc.codecs.vpx import Vp8Encoder
from aiortc.mediastreams import MediaStreamError

from smoke_demo import Input
from studio.api.app import create_app as studio_app
from studio.config import Settings
from studio.renderer.protocol import STREAM_VIDEO_FPS
from studio.media import StudioTrack
from studio.renderer.wav2lip_renderer import STREAM_SIZE, Renderer, create_app as renderer_app

logging.getLogger("aiortc.rtcdtlstransport").setLevel(logging.WARNING)


class VideoProbe:
    def __init__(self):
        self.studio = {}
        self.encoded = {}
        self.rtp = {}
        self.codec = None

    def install(self):
        recv = StudioTrack.recv_stream_frame
        async def record_studio(track):
            frame = await recv(track)
            if track.kind == "video":
                self.studio[frame.pts] = (time.perf_counter(), (frame.width, frame.height))
            return frame

        def record_encoder(encode):
            def record_encode(encoder, frame, force_keyframe=False):
                starts = time.perf_counter()
                packets, pts = encode(encoder, frame, force_keyframe)
                self.codec = type(encoder).__name__
                self.encoded[pts] = (starts, time.perf_counter(), len(packets))
                return packets, pts
            return record_encode

        return (patch.object(StudioTrack, "recv_stream_frame", record_studio),
                patch.object(H264Encoder, "encode", record_encoder(H264Encoder.encode)),
                patch.object(Vp8Encoder, "encode", record_encoder(Vp8Encoder.encode)))

    def attach(self, receiver):
        receive = receiver._handle_rtp_packet

        async def record_packet(packet, arrival_time_ms):
            if packet.marker:
                self.rtp.setdefault(packet.timestamp, time.perf_counter())
            await receive(packet, arrival_time_ms)

        receiver._handle_rtp_packet = record_packet

    def summarize(self, video, size):
        if not self.encoded or not self.rtp:
            return {"error": "missing encoder or RTP callback", "encoded": len(self.encoded), "rtp": len(self.rtp)}
        initial_pts = next(pts for pts, (_, _, packets) in self.encoded.items() if packets)
        initial_rtp = next(iter(self.rtp))
        decoded = {initial_pts + round(pts * 90000): arrival for arrival, pts in video}
        numbers = list(decoded)
        missing = {"studio": 0, "studio_placeholder": 0, "encoder": 0, "rtp": 0, "decoder": 0}
        gaps = []
        arrival_gaps = []
        for before, after in zip(numbers, numbers[1:]):
            arrival = round(1000 * (decoded[after] - decoded[before]), 1)
            if arrival >= 70:
                raw = [(initial_rtp + pts - initial_pts) & 0xffffffff for pts in (before, after)]
                if all(pts in self.encoded and pts in self.studio for pts in (before, after)) and all(
                    pts in self.rtp for pts in raw
                ):
                    arrival_gaps.append({
                        "client_ms": arrival,
                        "studio_ms": round(1000 * (self.studio[after][0] - self.studio[before][0]), 1),
                        "encode_ms": round(1000 * (self.encoded[after][1] - self.encoded[before][1]), 1),
                        "rtp_ms": round(1000 * (self.rtp[raw[1]] - self.rtp[raw[0]]), 1),
                    })
            stages = []
            step = 90000 // STREAM_VIDEO_FPS
            for pts in range(before + step, after, step):
                rtp_pts = (initial_rtp + pts - initial_pts) & 0xffffffff
                if pts not in self.studio:
                    stage = "studio"
                elif self.studio[pts][1] != size:
                    stage = "studio_placeholder"
                elif pts not in self.encoded or self.encoded[pts][2] == 0:
                    stage = "encoder"
                elif rtp_pts not in self.rtp:
                    stage = "rtp"
                else:
                    stage = "decoder"
                missing[stage] += 1
                stages.append(stage)
            if stages:
                starts, ends, _ = self.encoded.get(before, (0, 0, 0))
                gaps.append({"before_s": round((before - initial_pts) / 90000, 3),
                             "gap_ms": round((after - before) / 90), "missing": stages,
                             "previous_encode_ms": round(1000 * (ends - starts), 1),
                             "studio_to_next_ms": round(1000 * (self.studio[after][0] - self.studio[before][0]), 1)
                             if before in self.studio and after in self.studio else None})
        cost = sorted(1000 * (end - start) for pts, (start, end, _) in self.encoded.items()
                      if numbers[0] <= pts <= numbers[-1])
        return {"codec": self.codec, "missing_ticks": missing, "worst_gaps": sorted(gaps, key=lambda gap: -gap["gap_ms"])[:6],
                "worst_arrival_gaps": sorted(arrival_gaps, key=lambda gap: -gap["client_ms"])[:3],
                "encode_p95_ms": round(cost[int(0.95 * len(cost))], 1), "encode_max_ms": round(cost[-1], 1)}


def save_excerpt(path, frames, size):
    with av.open(str(path), "w") as output:
        video = output.add_stream("libx264", rate=STREAM_VIDEO_FPS)
        video.width, video.height = size
        video.pix_fmt = "yuv420p"
        audio = output.add_stream("aac", rate=48000)
        for _, kind, frame in sorted(frames, key=lambda item: item[0]):
            if kind == "video":
                pts = round(frame.time * STREAM_VIDEO_FPS)
                frame = frame.reformat(*size, format="yuv420p")
                frame.pts, frame.time_base = pts, Fraction(1, STREAM_VIDEO_FPS)
                packets = video.encode(frame)
            else:
                packets = audio.encode(frame)
            for packet in packets:
                output.mux(packet)
        for stream in (video, audio):
            for packet in stream.encode():
                output.mux(packet)


async def bench(base, duration, excerpt, size, probe):
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    source = Input(Path(__file__).parents[1] / "fixtures/smoke-input.wav")
    clock = asyncio.get_running_loop()
    counts = {"audio": 0, "video": 0}
    frames_by_time = []
    video_times = []
    audio_offsets = []
    gaps = 0
    drains = []
    ready = asyncio.Event()

    async def consume(track):
        nonlocal gaps
        try:
            while True:
                frame = await track.recv()
                now = clock.time()
                counts[track.kind] += 1
                if track.kind == "video":
                    if (frame.width, frame.height) == size:
                        video_times.append((now, frame.time))
                        ready.set()
                    elif ready.is_set():
                        gaps += 1
                elif ready.is_set():
                    audio_offsets.append(now - frame.time)
                if excerpt and frame.time <= 5:
                    frames_by_time.append((frame.time, track.kind, frame))
        except MediaStreamError:
            pass

    @pc.on("track")
    def on_track(track):
        drains.append(asyncio.create_task(consume(track)))

    pc.addTrack(source)
    video = pc.addTransceiver("video", direction="recvonly")
    probe.attach(video.receiver)
    async with aiohttp.ClientSession(raise_for_status=True, timeout=aiohttp.ClientTimeout(total=12)) as http:
        session_url = None
        try:
            await pc.setLocalDescription(await pc.createOffer())
            async with http.post(base + "/api/rtc", json={
                "type": "offer", "sdp": pc.localDescription.sdp, "mode": "direct",
            }) as response:
                answer = await response.json()
            session_url = base + "/api/sessions/" + answer["session"]
            await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], answer["type"]))
            await asyncio.wait_for(ready.wait(), 15)
            end = video_times[0][0] + duration
            recording_seconds = len(source.data) / (2 * source.rate)
            while clock.time() < end:
                await asyncio.sleep(min(recording_seconds + 1.5, end - clock.time()))
                source.repeat()
            async with http.get(session_url + "/trace") as response:
                trace = await response.json()
            first, last = video_times[0], video_times[-1]
            video_offset = statistics.median(arrival - pts for arrival, pts in video_times)
            audio_offset = statistics.median(audio_offsets)
            windows = [sum(first[0] + i <= arrival < first[0] + i + 5 for arrival, _ in video_times) / 5
                       for i in range(0, duration - 4, 5)]
            print(json.dumps({
                "size": size, "video_frames": len(video_times), "audio_frames": counts["audio"],
                "video_fps": round((len(video_times) - 1) / (last[0] - first[0]), 2),
                "five_second_fps": windows, "placeholder_after_start": gaps,
                "first_frame_from_mic_ms": round((first[0] - source.start) * 1000),
                "video_minus_audio_arrival_ms": round(1000 * (video_offset - audio_offset)),
                "largest_video_pts_gap_ms": round(1000 * max(b[1] - a[1]
                                                            for a, b in zip(video_times, video_times[1:]))),
                "largest_video_arrival_gap_ms": round(1000 * max(b[0] - a[0]
                                                                for a, b in zip(video_times, video_times[1:]))),
                "studio_trace": trace,
                "video_probe": probe.summarize(video_times, size),
            }), flush=True)
        finally:
            for task in drains:
                task.cancel()
            await asyncio.gather(*drains, return_exceptions=True)
            await asyncio.wait_for(pc.close(), 5)
            if session_url:
                async with http.delete(session_url):
                    pass
    if excerpt:
        save_excerpt(excerpt, frames_by_time, size)


async def main(args):
    renderer = Renderer(args.model, args.avatar)
    async with TestServer(renderer_app(renderer)) as backend:
        with tempfile.TemporaryDirectory() as directory:
            os.environ.update(STUDIO_DIRECT_RENDER_URL=str(backend.make_url("/stream")).replace("http:", "ws:", 1),
                              STUDIO_DATA_DIR=directory, LLM_BASE_URL="http://127.0.0.1:9")
            async with TestServer(studio_app(Settings.load())) as studio:
                probe = VideoProbe()
                studio_probe, h264_probe, vp8_probe = probe.install()
                with studio_probe, h264_probe, vp8_probe:
                    await bench(str(studio.make_url("")).rstrip("/"), args.seconds, args.excerpt, STREAM_SIZE, probe)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("avatar", type=Path)
    parser.add_argument("--seconds", type=int, default=25)
    parser.add_argument("--excerpt", type=Path)
    asyncio.run(main(parser.parse_args()))
