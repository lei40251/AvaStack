"""用录音验证隔离的原声直驱 WebRTC 入口。"""

import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from av import VideoFrame

from smoke_demo import Input
from studio.direct import MAX_PLAYOUT_PAIRS, PCM_CHUNK, DirectStream
from studio.media import StudioTrack

logging.getLogger("aiortc.rtcdtlstransport").setLevel(logging.WARNING)


async def verify_playout():
    stream = DirectStream()
    session = SimpleNamespace(direct=stream)
    audio = StudioTrack(session, "audio", 16000)
    video = StudioTrack(session, "video")
    first, second = b"\x01\x00" * 320, b"\x02\x00" * 320
    picture = VideoFrame(320, 180)
    stream.publish(first + second, picture)
    audio.direct_tick = stream.first_slot * 2
    video.direct_tick = stream.first_slot
    frame_a, frame_v = await asyncio.gather(audio.recv(), video.recv())
    frame_b = await audio.recv()
    assert frame_v is picture and frame_v.time == frame_a.time
    assert frame_b.pts - frame_a.pts == 320
    assert bytes(frame_a.planes[0])[:PCM_CHUNK] == first
    assert bytes(frame_b.planes[0])[:PCM_CHUNK] == second
    first_pts = frame_v.pts
    held = await video.recv()
    assert held is picture and held.pts - first_pts == 3600 and stream.held_video_frames == 1
    recovered = VideoFrame(320, 180)
    stream.pairs[video.direct_tick] = (first + second, recovered)
    assert await video.recv() is recovered
    assert recovered.pts - first_pts == 7200 and stream.held_video_frames == 1
    for _ in range(MAX_PLAYOUT_PAIRS * 2):
        stream.publish(first + second, picture)
    assert len(stream.pairs) <= MAX_PLAYOUT_PAIRS and stream.dropped > 0

    late_picture = VideoFrame(320, 180)
    delayed = DirectStream(origin=asyncio.get_running_loop().time() - 0.085, video_delay=0.03)
    delayed.pairs[0] = (first + second, late_picture)
    catchup = StudioTrack(SimpleNamespace(direct=delayed), "video")
    assert await catchup.recv() is late_picture
    assert late_picture.pts == 0


async def main(base):
    await verify_playout()
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    source = Input(Path(__file__).parents[1] / "fixtures/smoke-input.wav")
    counts = {"audio": 0, "video": 0}
    signal = {"audio": asyncio.Event(), "video": asyncio.Event()}
    drains = []

    async def drain(track):
        try:
            while True:
                frame = await track.recv()
                counts[track.kind] += 1
                if track.kind == "audio":
                    if max(memoryview(frame.planes[0]).cast("h")) > 900:
                        signal["audio"].set()
                elif memoryview(frame.planes[0])[frame.width // 2] > 60:
                    signal["video"].set()
        except MediaStreamError:
            pass

    @pc.on("track")
    def on_track(track):
        drains.append(asyncio.create_task(drain(track)))

    pc.addTrack(source)
    pc.addTransceiver("video", direction="recvonly")
    async with aiohttp.ClientSession(raise_for_status=True) as http:
        url = None
        try:
            await pc.setLocalDescription(await pc.createOffer())
            async with http.post(base + "/api/rtc", json={
                "type": "offer", "sdp": pc.localDescription.sdp, "mode": "direct", "auto": True,
            }) as response:
                answer = await response.json()
            url = base + "/api/sessions/" + answer["session"]
            await pc.setRemoteDescription(RTCSessionDescription(answer["sdp"], answer["type"]))
            try:
                async with asyncio.timeout(12):
                    await asyncio.gather(*(event.wait() for event in signal.values()))
            except TimeoutError:
                async with http.get(url + "/trace") as response:
                    raise AssertionError((await response.json(), counts,
                                          {kind: event.is_set() for kind, event in signal.items()}))
            async with http.get(url + "/trace") as response:
                trace = await response.json()
                assert trace["state"] == "streaming" and trace["pairs"] >= 10, trace
                assert trace["buffered_pairs"] <= MAX_PLAYOUT_PAIRS, trace
            assert counts["audio"] > 0 and counts["video"] > 0, counts
            print(trace, counts)
        finally:
            if url:
                async with http.delete(url) as response:
                    assert (await response.json())["closed"]
                async with http.get(url + "/trace", raise_for_status=False) as response:
                    assert response.status == 404
            await pc.close()
            await asyncio.gather(*drains)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
