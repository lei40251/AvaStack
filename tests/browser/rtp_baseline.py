"""在隔离的本机 Studio 中运行固定音视频 Chrome 基线，临时抓包仅用于核验计数。"""
import asyncio
import json
import os
import tempfile
import time
from collections import deque
from pathlib import Path

from aiohttp import web
from aiortc.rtp import RtpPacket, is_rtcp
from aiortc.sdp import SessionDescription
from test_rtc_diagnostics import packets

os.environ["RTP_BASELINE"] = "1"
from comparison_server import ADAPTIVE, ROOT, Settings, main

configure_loss = main.configure_uplink_loss
RECOVERY = os.getenv("RTP_RECOVERY_TEST") == "1"


def configure_test_link(pc, config, diagnostics):
    configure_loss(pc, config, diagnostics)
    if ADAPTIVE:
        from adaptive_link import install
        return install(pc, diagnostics)
    # 仅带宽突降场景使用视频限速。令牌桶不排队，超额丢弃，音频和 RTCP 始终放行。
    if config.mode != "off" or config.target != "video":
        return
    sender = next(t.sender for t in pc.getTransceivers() if t.kind == "video")
    transport = sender.transport
    original = transport._send_rtp
    start = last = None
    budget = 1500
    counts = [0, 0, 0]
    dropped = 0

    async def send(data):
        nonlocal start, last, budget, dropped
        if not is_rtcp(data) and RtpPacket.parse(data).ssrc in (sender._ssrc, sender._rtx_ssrc):
            now = time.monotonic()
            if start is None:
                start = last = now
            elapsed = now - start
            phase = 0 if elapsed < 4 else 1 if elapsed < 8 else 2
            if phase == 1:
                budget = min(1500, budget + (now - last) * 3000)
                last = now
                if len(data) > budget:
                    dropped += 1
                    return
                budget -= len(data)
            counts[phase] += len(data)
        await original(data)

    transport._send_rtp = send
    stop = sender.stop

    async def finish():
        await stop()
        diagnostics.event("limit.summary", rtp_bytes=counts, dropped_packets=dropped, cap_kbps=24)

    sender.stop = finish


def video_traffic(rtc, manifest):
    # 明文抓包位于扩展封包之后、模拟丢包之前。按 Answer 的视频 PT 计入冗余与重传。
    answer = SessionDescription.parse((rtc / "answer.sdp").read_text(encoding="utf-8"))
    video = next(m for m in answer.media if m.kind == "video")
    types = {c.payloadType for c in video.rtp.codecs}
    ports = {transport["rtp_ports"][0] for transport in manifest["transports"]}
    size = count = peak = window_bytes = 0
    window = deque()
    for stamp, source, _, data in packets(rtc / "media.pcapng"):
        if source in ports and RtpPacket.parse(data).payload_type in types:
            size += len(data)
            count += 1
            while window and stamp - window[0][0] >= 10_000_000:
                window_bytes -= window.popleft()[1]
            window.append((stamp, len(data)))
            window_bytes += len(data)
            peak = max(peak, window_bytes)
    if not count:
        raise RuntimeError("缺少视频 RTP 发送记录")
    return {"attempted_packets": count, "attempted_bytes": size, "peak_10ms_bytes": peak}


def collect(directory, rows):
    if len(rows) != (2 if ADAPTIVE else 6 if RECOVERY else 13):
        raise RuntimeError("Chrome 场景不完整")
    for row in rows:
        rtc = directory / row.pop("session") / "rtc"
        manifest = json.loads((rtc / "manifest.json").read_text(encoding="utf-8"))
        if manifest["error"] or manifest["dropped_records"] or manifest["truncated"]:
            raise RuntimeError("诊断记录不完整")
        row["video_rtp"] = video_traffic(rtc, manifest)
        row["repair"] = {"mode": row["repair"], "negotiated": [], "summaries": []}
        start = None
        timeline = []
        for line in (rtc / "signaling.jsonl").read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            name = event["event"]
            fields = {k: v for k, v in event.items() if k not in ("session", "event", "utc_ns", "elapsed_ns")}
            if name == "repair.negotiated":
                row["repair"]["negotiated"].append(fields)
            if name == "repair.summary":
                row["repair"]["summaries"].append(fields)
            if ADAPTIVE:
                if name == "link.start":
                    start = event["elapsed_ns"]
                if name == "link.summary":
                    if fields["error"]:
                        raise RuntimeError(fields["error"])
                    row["link"] = fields["samples"]
                if name in ("twcc.feedback.received", "video.encoder.bitrate", "twcc.packet.error") or (
                        name == "video.feedback" and fields["feedback"] == "remb"):
                    timeline.append(dict(fields, name=name, stamp=event["elapsed_ns"]))
            if name in ("audio.loss.summary", "video.loss.summary", "audio.decoder.summary", "limit.summary",
                        "video.send.summary"):
                row[name] = fields
        if ADAPTIVE:
            link = row.get("link", [])
            if (start is None or len(link) != 18 or not any(s["dropped"] for s in link[4:10])
                    or not all(any(s["delivered"] for s in phase) for phase in (link[:4], link[4:10], link[10:]))):
                raise RuntimeError("缺少限速前、限速中或恢复期的视频发送记录，或限速未造成丢包")
            for event in timeline:
                event["ms"] = round((event.pop("stamp") - start) / 1e6)
            if (any(e["name"] == "twcc.packet.error" for e in timeline)
                    or not any(e["name"] == "video.encoder.bitrate" for e in timeline)
                    or not any(e["name"] == "twcc.feedback.received" and e["ms"] >= 10000 for e in timeline)):
                raise RuntimeError("TWCC 解析出错、缺少编码器配置或恢复期反馈")
            row["timeline"] = timeline
        if {item["codec"].lower() for item in row["repair"]["negotiated"]} != {"audio/opus", "video/" + row["video"].lower()}:
            raise RuntimeError("实际协商的主编码与基线不一致")
        if row["mode"] != "off":
            for kind in ("audio", "video"):
                if not row[kind + ".loss.summary"]["dropped_packets"]:
                    raise RuntimeError("未实际注入丢包")
        if row.get("bandwidth"):
            limit = row["limit.summary"]
            if not limit["dropped_packets"] or not all(limit["rtp_bytes"]):
                raise RuntimeError("未覆盖限速和恢复")
        if row["audio.decoder.summary"]["errors"]:
            raise RuntimeError("音频解码错误")
    return rows


async def run(directory):
    port = int(os.getenv("RTP_TEST_PORT", "29531"))
    settings = Settings(port=port, origin="", asr_url="", tts_url="", tts_speaker="", tts_sample_rate=22050,
                        render_url="", llm_url="", llm_model="", llm_key="", turn_url="", turn_secret="",
                        data_dir=directory, opus_fec=True, rtc_diagnostics=True)
    main.configure_uplink_loss = configure_test_link
    runner = web.AppRunner(main.create_app(settings), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        output = directory / "browser.json"
        env = dict(os.environ, STUDIO_TEST_URL=f"http://127.0.0.1:{port}/", RTP_BROWSER_OUTPUT=str(output))
        proc = await asyncio.create_subprocess_exec("node", str(Path(__file__).with_name("uplink_loss.cjs")), env=env)
        if await proc.wait():
            raise RuntimeError("Chrome 基线执行失败")
    finally:
        await runner.cleanup()
    rows = collect(directory, json.loads(output.read_text(encoding="utf-8")))
    target = ROOT / ".local/weaknet" / ("rtp-recovery.json" if RECOVERY else "rtp-browser.json")
    if ADAPTIVE:
        target = target.with_name("rtp-adaptation.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(target)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="studio-rtp-") as temp:
        asyncio.run(run(Path(temp)))
