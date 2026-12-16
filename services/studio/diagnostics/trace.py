# 单轮对话的阶段事件、耗时与 RTP 计数快照
# 实时响应可带文本预览，持久化结果记录结构化诊断；通过临时文件替换避免读取半份记录
import asyncio
import json
import time
from collections import Counter
from operator import itemgetter
from pathlib import Path

RTP_COUNTERS = ("packetsSent", "packetsReceived", "packetsLost")
RTP_KEY = itemgetter("type", "kind", "ssrc")

STAGES = ("asr", "llm", "tts", "render", "media")


def rtp_delta(start, end):
    """RTCP 报告源可由音视频共用。两端都能唯一定位的流才计算差值。"""
    before = {RTP_KEY(row): row for row in start}
    start_counts = Counter(map(RTP_KEY, start))
    end_counts = Counter(map(RTP_KEY, end))
    result = []
    for row in end:
        key = RTP_KEY(row)
        delta = {name: row[name] for name in ("type", "kind", "ssrc")}
        if start_counts[key] == end_counts[key] == 1:
            baseline = before[key]
            counters = {k: row[k] - baseline[k] for k in RTP_COUNTERS if k in row and k in baseline}
            # 收发总数回退意味着基线不再可靠。迟到包可能单独使累计丢包数减少。
            if counters.get("packetsSent", 0) >= 0 and counters.get("packetsReceived", 0) >= 0:
                delta.update(counters)
        result.append(delta)
    return result


class Trace:
    def __init__(self, session, identifier):
        self.session = session
        self.identifier = identifier
        self.status = "recording"
        self.started = time.perf_counter()
        self.utc_ms = time.time_ns() // 1_000_000
        self.events = []
        self.asr_preview = ""
        self.reply_preview = ""
        self.mark("input.start")

    # 追加带相对时间的阶段事件，用于后续状态和耗时计算
    def mark(self, stage, **fields):
        self.events.append({"ms": round((time.perf_counter() - self.started) * 1000, 2),
                            "stage": stage, **fields})

    def snapshot(self, *, live=False):
        """生成轮次状态和耗时，正文预览只出现在实时响应中。"""
        now = round((time.perf_counter() - self.started) * 1000, 2)
        by_stage = {event["stage"]: event for event in self.events}
        marks = {stage: event["ms"] for stage, event in by_stage.items()}
        elapsed = {stage: round(marks[stage + ".end"] - marks[stage + ".start"], 2)
                   for stage in STAGES if stage + ".start" in marks and stage + ".end" in marks}
        for name, start, end in (
            ("after_input_to_asr", "input.end", "asr.end"),
            ("after_voice_to_audio", "input.last_voice", "media.audio_first_frame"),
            ("after_input_to_audio", "input.end", "media.audio_first_frame"),
            ("after_input_to_video", "input.end", "media.video_first_frame"),
        ):
            if start in marks and end in marks:
                elapsed[name] = round(marks[end] - marks[start], 2)
        post_capture = {stage: elapsed[stage] for stage in ("llm", "tts", "render") if stage in elapsed}
        if "after_input_to_asr" in elapsed:
            post_capture["asr_tail"] = elapsed["after_input_to_asr"]
        slowest = max(post_capture, key=post_capture.get) if post_capture else None
        failure = next((event for event in reversed(self.events) if event["stage"] == "failure"), {})
        modules = {}
        for stage in STAGES:
            start = marks.get(stage + ".start")
            duration = elapsed.get(stage)
            state = "waiting"
            if failure.get("at") == stage:
                state = "failed"
            elif duration is not None:
                state = "complete"
            elif start is not None:
                state = "running" if self.status in ("recording", "processing", "playing") else "stopped"
                duration = round(now - start, 2) if state == "running" else None
            modules[stage] = {"state": state, "elapsed_ms": duration}
        result = {"session": self.session, "turn": self.identifier, "status": self.status,
                  "started_utc_ms": self.utc_ms, "duration_ms": elapsed, "modules": modules,
                  "slowest_completed_stage": slowest, "events": list(self.events)}
        if "media.rtp_start" in by_stage and "media.rtp" in by_stage:
            result["rtp_delta"] = rtp_delta(by_stage["media.rtp_start"]["streams"], by_stage["media.rtp"]["streams"])
        if live:
            result.update(asr_preview=self.asr_preview, reply_preview=self.reply_preview)
        return result

    # 序列化最终轮次快照，并在线程中原子写入会话目录
    async def save(self, directory: Path):
        target = directory / self.session / (self.identifier + ".json")
        content = json.dumps(self.snapshot(), ensure_ascii=False, indent=2)
        await asyncio.to_thread(write_atomic, target, content)


def write_atomic(target, content):
    # 写完再替换，避免并行下载读到半份 JSON。
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(target)
