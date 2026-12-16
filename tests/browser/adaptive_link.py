"""仅供 Chrome 回环测试。模拟下行视频的有限排队和带宽变化。"""
import asyncio
from time import perf_counter

from aiortc.rtp import RtpPacket, is_rtcp


def install(pc, diagnostics):
    sender = next(t.sender for t in pc.getTransceivers() if t.kind == "video")
    transport = sender.transport
    send, stop = transport._send_rtp, sender.stop
    pending = asyncio.Queue(maxsize=256)
    start = None
    due = 0.0
    samples = [dict(cap_kbps=780 if 4 <= i < 10 else 4000, attempted=0, primary=0,
                    delivered=0, dropped=0, peak_delay_ms=0) for i in range(18)]

    def sample(now):
        return samples[min(len(samples) - 1, int(now - start))]

    async def drain():
        while True:
            deadline, data = await pending.get()
            await asyncio.sleep(max(0, deadline - perf_counter()))
            try:
                await send(data)
            except ConnectionError:
                # 浏览器结束观测后先关闭 DTLS，队尾包可能尚未送出。
                if transport.state != "connected" and perf_counter() - start >= 17.5:
                    return
                raise
            sample(perf_counter())["delivered"] += len(data)

    worker = asyncio.create_task(drain())

    async def enqueue(data):
        nonlocal start, due
        if is_rtcp(data):
            return await send(data)
        packet = RtpPacket.parse(data)
        if packet.ssrc not in (sender._ssrc, sender._rtx_ssrc, sender._repair_ssrc):
            return await send(data)
        now = perf_counter()
        if start is None:
            start = now
            diagnostics.event("link.start")
        row = sample(now)
        row["attempted"] += len(data)
        if packet.ssrc == sender._ssrc:
            row["primary"] += len(data)
        deadline = max(now, due) + len(data) * 8 / (row["cap_kbps"] * 1000)
        if deadline - now > 0.12 or pending.full():
            row["dropped"] += 1
            return
        due = deadline
        row["peak_delay_ms"] = max(row["peak_delay_ms"], round((due - now) * 1000, 2))
        pending.put_nowait((due, data))

    async def finish():
        try:
            await stop()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            error = None if worker.cancelled() else worker.exception()
            diagnostics.event("link.summary", samples=samples, error=str(error) if error else None)

    transport._send_rtp = enqueue
    sender.stop = finish
