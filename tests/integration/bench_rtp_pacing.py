"""隔离视频发送节奏，用同一批分片对比发送函数出口的 5 ms 峰值。"""
import asyncio
import statistics
import time
from collections import OrderedDict, deque
from types import SimpleNamespace

from aiortc.rtp import HeaderExtensionsMap, RtpPacket
from studio.rtc.extended_media import ExtendedMedia
from studio.rtc.video_send import VideoSendPolicy


async def measure(paced):
    media = ExtendedMedia.__new__(ExtendedMedia)
    policy = VideoSendPolicy(True) if paced else None
    ctx = SimpleNamespace(video=policy, sender=SimpleNamespace(_ssrc=1, _RTCRtpSender__octet_count=0),
                          primary=SimpleNamespace(payloadType=96), offset=0, map=HeaderExtensionsMap(),
                          twcc=False, red=None, flex=None, ulp=None, history=OrderedDict())
    payloads = [bytes(1100)] * 24
    spans, peaks = [], []
    for frame in range(30):
        times = []

        async def wire(raw):
            times.append(time.perf_counter())

        if policy:
            policy.start_frame(payloads, 1000000)
        for i, payload in enumerate(payloads):
            packet = RtpPacket(payload_type=96, sequence_number=frame * len(payloads) + i,
                               timestamp=frame * 4500, marker=int(i == len(payloads) - 1), ssrc=1, payload=payload)
            await media.send_rtp(None, ctx, packet, wire)
        assert len(times) == len(payloads)
        spans.append((times[-1] - times[0]) * 1000)
        window, peak = deque(), 0
        for stamp in times:
            while window and stamp - window[0] >= 0.005:
                window.popleft()
            window.append(stamp)
            peak = max(peak, len(window))
        peaks.append(peak)
    return dict(paced=paced, median_peak_5ms=statistics.median(peaks),
                median_frame_span_ms=round(statistics.median(spans), 3),
                max_frame_span_ms=round(max(spans), 3))


async def run():
    for paced in (False, True):
        print(await measure(paced))


if __name__ == "__main__":
    asyncio.run(run())
