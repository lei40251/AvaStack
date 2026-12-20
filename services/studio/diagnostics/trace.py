"""轮次事件、耗时、快照和原子写入。

功能：记录一轮中的诊断事件与耗时快照，并原子写入文件。
上游：session/turn.py（创建 Trace）、session/conversation.py 等调用方。
下游：diagnostics/statistics.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import json  # 标准库 json：JSON 解析与序列化
import time  # 标准库 time：时间函数
from pathlib import Path  # 标准库 pathlib：文件路径

from .statistics import rtp_delta  # 项目内：RTP 统计差值

STAGES = ("asr", "llm", "tts", "render", "media")


# 每个 Turn 独有一份阶段事件记录，供实时 API 和最终 JSON 查看耗时与失败原因
class Trace:
    def __init__(self, session, identifier):
        self.session = session
        self.identifier = identifier
        self.status = "recording"
        self.started = time.perf_counter()
        # UTC 毫秒用于跨系统查找轮次；阶段耗时使用 perf_counter 单调计时，避免系统时钟调整影响
        self.utc_ms = time.time_ns() // 1_000_000
        self.events = []
        self.asr_preview = ""
        self.reply_preview = ""
        self.mark("input.start")

    # 追加带相对时间的阶段事件，用于后续状态和耗时计算
    # **fields 是额外字段的关键字参数字典，例如 reason、characters、frames；用 ** 解包合并到事件对象
    def mark(self, stage, **fields):
        self.events.append({"ms": round((time.perf_counter() - self.started) * 1000, 2),
                            "stage": stage, **fields})

    def snapshot(self, *, live=False):
        """生成轮次状态和耗时，正文预览只出现在实时响应中。"""
        # 把事件按阶段构造成字典，后出现的同名事件覆盖早期值；marks 只保存相对毫秒值
        now = round((time.perf_counter() - self.started) * 1000, 2)
        by_stage = {event["stage"]: event for event in self.events}
        marks = {stage: event["ms"] for stage, event in by_stage.items()}
        # 只有 start 和 end 同时存在才计算该阶段耗时，失败或取消的阶段可能没有 end
        elapsed = {stage: round(marks[stage + ".end"] - marks[stage + ".start"], 2)
                   for stage in STAGES if stage + ".start" in marks and stage + ".end" in marks}
        # 专项跨阶段指标用于看识别提交后等待 ASR、音频首帧和视频首帧的时间；历史 last_voice 指标仅在相应事件存在时计算
        for name, start, end in (
            ("after_input_to_asr", "input.end", "asr.end"),
            ("after_voice_to_audio", "input.last_voice", "media.audio_first_frame"),
            ("after_input_to_audio", "input.end", "media.audio_first_frame"),
            ("after_input_to_video", "input.end", "media.video_first_frame"),
        ):
            if start in marks and end in marks:
                elapsed[name] = round(marks[end] - marks[start], 2)
        # 只比较已完成的生成、合成、渲染和识别尾部耗时，找出当前最大的候选瓶颈
        post_capture = {stage: elapsed[stage] for stage in ("llm", "tts", "render") if stage in elapsed}
        if "after_input_to_asr" in elapsed:
            post_capture["asr_tail"] = elapsed["after_input_to_asr"]
        slowest = max(post_capture, key=post_capture.get) if post_capture else None
        # reversed 从最后开始搜索失败事件；next 的默认空字典避免没有失败事件时抛异常
        failure = next((event for event in reversed(self.events) if event["stage"] == "failure"), {})
        modules = {}
        for stage in STAGES:
            start = marks.get(stage + ".start")
            duration = elapsed.get(stage)
            # 按失败、已结束、正在执行和已停止的顺序确定每个模块当前状态
            state = "waiting"
            if failure.get("at") == stage:
                state = "failed"
            elif duration is not None:
                state = "complete"
            elif start is not None:
                state = "running" if self.status in ("recording", "processing", "playing") else "stopped"
                duration = round(now - start, 2) if state == "running" else None
            modules[stage] = {"state": state, "elapsed_ms": duration}
        # 快照包含事件列表副本及当前状态，避免调用者直接更改 Trace 的列表对象
        result = {"session": self.session, "turn": self.identifier, "status": self.status,
                  "started_utc_ms": self.utc_ms, "duration_ms": elapsed, "modules": modules,
                  "slowest_completed_stage": slowest, "events": list(self.events)}
        # 只有轮次开始和结束的 RTP 快照都存在时计算实际收发计数差
        if "media.rtp_start" in by_stage and "media.rtp" in by_stage:
            result["rtp_delta"] = rtp_delta(by_stage["media.rtp_start"]["streams"], by_stage["media.rtp"]["streams"])
        # live=True 附加文本预览供页面实时显示；默认持久化快照不保存识别或回复正文
        if live:
            result.update(asr_preview=self.asr_preview, reply_preview=self.reply_preview)
        return result

    # 序列化最终轮次快照，并在线程中原子写入会话目录
    async def save(self, directory: Path):
        # Path 的 / 运算符拼接目录和文件名；ensure_ascii=False 让日志中的中文保持可读
        target = directory / self.session / (self.identifier + ".json")
        content = json.dumps(self.snapshot(), ensure_ascii=False, indent=2)
        # 文件写入会阻塞，将其放到线程执行，事件循环可以继续处理媒体会话
        await asyncio.to_thread(write_atomic, target, content)


def write_atomic(target, content):
    # 写完再替换，避免并行下载读到半份 JSON。
    # parents=True 自动创建缺失的会话父目录，exist_ok=True 允许目录已存在
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(target)
