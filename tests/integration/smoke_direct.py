"""用录音验证隔离的原声直驱 WebRTC 入口。"""

import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame, VideoFrame

from smoke_demo import Input
from studio.renderer.direct_stream import MAX_DIRECT_PAIRS, DirectStream
from studio.renderer.protocol import PCM_CHUNK_BYTES
from studio.media import StudioTrack

logging.getLogger("aiortc.rtcdtlstransport").setLevel(logging.WARNING)


async def verify_playout():
    stream = DirectStream()
    session = SimpleNamespace(direct_stream=stream)
    audio = StudioTrack(session, "audio", 16000)
    video = StudioTrack(session, "video")
    first, second = b"\x01\x00" * 320, b"\x02\x00" * 320
    picture = VideoFrame(320, 180)
    # 40 ms 配对时隙 14 不在 50 ms 采样点上，选择两者对齐的时隙 15。
    stream.publish_audio(first + second)
    slot = stream.publish_audio(first + second)
    assert slot == 15
    await stream.accept(first + second, picture, None, False, slot)
    stream.publish_audio(first + second)
    audio.direct_tick = slot * 2
    video.direct_tick = 12
    frame_a, frame_v = await asyncio.gather(audio.recv(), video.recv())
    frame_b = await audio.recv()
    assert frame_v is picture and frame_v.time == frame_a.time
    assert frame_b.pts - frame_a.pts == 320
    assert bytes(frame_a.planes[0])[:PCM_CHUNK_BYTES] == first
    assert bytes(frame_b.planes[0])[:PCM_CHUNK_BYTES] == second
    first_pts = frame_v.pts
    held = await video.recv()
    assert held is picture and held.pts - first_pts == 4500 and stream.held_video_frames == 1
    assert bytes((await audio.recv()).planes[0])[:PCM_CHUNK_BYTES] == first
    late = VideoFrame(320, 180)
    stream.pairs[16] = (first + second, late)
    assert await video.recv() is late
    assert late.pts - first_pts == 9000 and stream.late_video_frames == 1
    recovered = VideoFrame(320, 180)
    stream.pairs[18] = (first + second, recovered)
    assert await video.recv() is recovered
    assert recovered.pts - first_pts == 13500 and stream.held_video_frames == 1
    # 第 16 个视频 tick 对应时隙 20，应跳过时隙 19。
    stream.pairs[19] = (first + second, late)
    stream.pairs[20] = (first + second, picture)
    assert await video.recv() is picture and picture.pts - first_pts == 18000
    for _ in range(MAX_DIRECT_PAIRS * 2):
        stream.publish_audio(first + second)
    assert len(stream.pairs) == MAX_DIRECT_PAIRS

    late_picture = VideoFrame(320, 180)
    delayed = DirectStream(origin=asyncio.get_running_loop().time() - 0.085, video_delay=0.03)
    delayed.pairs[0] = (first + second, late_picture)
    catchup = StudioTrack(SimpleNamespace(direct_stream=delayed), "video")
    assert await catchup.recv() is late_picture
    assert late_picture.pts == 0


async def verify_renderer_recovery():
    stream = DirectStream()
    restored = asyncio.Event()
    attempts = []
    pcm = b"\x01\x00" * 320

    async def recv():
        await asyncio.sleep(0.02)
        frame = AudioFrame(format="s16", layout="mono", samples=320)
        frame.planes[0].update(pcm)
        return frame

    async def exchange(_http, _url, chunks):
        pair, _, _, slot = await anext(chunks)
        attempts.append(slot)
        if len(attempts) == 1:
            raise ConnectionError("test Renderer restart")
        await stream.accept(pair, VideoFrame(320, 180), None, False, slot)
        restored.set()
        await asyncio.Future()

    stream.exchange = exchange
    track = SimpleNamespace(recv=recv)
    resampler = SimpleNamespace(resample=lambda frame: [frame])
    task = asyncio.create_task(stream.run(None, None, track, resampler))
    try:
        await asyncio.wait_for(restored.wait(), 2)
        assert attempts[1] > attempts[0] + 5
        assert stream.pairs[attempts[1]][0] == pcm * 2
        assert stream.pairs[attempts[1]][1] is not None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def main(base):
    await verify_playout()
    await verify_renderer_recovery()
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    source = Input(Path(__file__).parents[1] / "fixtures/smoke-input.wav")
    counts = {"audio": 0, "video": 0}
    signal = {"audio": asyncio.Event(), "video": asyncio.Event()}
    drains = []

    async def drain(track):
        # 测试画面随音量变亮，真实头像则是局部运动。跳过黑色占位帧后比较缩略图。
        first_picture = None
        try:
            while True:
                frame = await track.recv()
                counts[track.kind] += 1
                if track.kind == "audio":
                    if max(memoryview(frame.planes[0]).cast("h")) > 900:
                        signal["audio"].set()
                elif not signal["video"].is_set():
                    plane = frame.reformat(width=96, height=96, format="gray").planes[0]
                    data = bytes(plane)
                    picture = b"".join(data[i:i + 96] for i in range(0, 96 * plane.line_size, plane.line_size))
                    if max(picture) > 30:
                        if first_picture is None:
                            first_picture = picture
                        elif picture != first_picture:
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
                assert trace["buffered_pairs"] <= MAX_DIRECT_PAIRS, trace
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
