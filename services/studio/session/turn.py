"""单轮录音、队列容量和结束条件。"""

import asyncio
import uuid

from ..diagnostics.trace import Trace

# 16 kHz × 2 字节 × 15 秒，限制单轮输入 PCM 总量
INPUT_LIMIT = 16000 * 2 * 15
# 队列帧数上限之外另留终止标记位置，避免积压时无法结束消费
BUFFERED_FRAMES = 100


class Turn:
    """一轮录音的 PCM 队列、结束条件和诊断记录。"""

    def __init__(self, session, *, streaming=False):
        self.trace = Trace(session, uuid.uuid4().hex)
        # 留一个位置给结束标记，录音积压时 ASR 仍能读到终止信号。
        self.audio = None if streaming else asyncio.Queue(maxsize=BUFFERED_FRAMES + 1)
        self.transcript = asyncio.get_running_loop().create_future() if streaming else None
        self.total = 0
        self.recording = True
        self.running = False
        self.overloaded = False
        self.last_voice_ms = None
        self.timer = asyncio.get_running_loop().call_later(15, self.end, "duration_limit")

    # 将输入 PCM 放入有界录音队列，达到容量或时长限制时终止本轮录音
    def push(self, data, input_rate):
        if not self.recording:
            return
        if self.audio.qsize() >= BUFFERED_FRAMES:
            self.overloaded = True
            self.end("asr_backpressure")
            return
        data = data[: INPUT_LIMIT - self.total]
        if not self.total:
            self.trace.mark("input.first_frame", input_rate=input_rate)
        self.audio.put_nowait(data)
        self.total += len(data)
        if self.total >= INPUT_LIMIT:
            self.end("duration_limit")

    # 结束当前录音并投递终止标记，使 ASR 消费端能够退出等待
    def end(self, reason="user"):
        if self.recording:
            self.recording = False
            self.timer.cancel()
            self.trace.status = "processing"
            if self.last_voice_ms is not None:
                self.trace.events.append({"stage": "input.last_voice", "ms": self.last_voice_ms})
            self.trace.mark("input.end", reason=reason, audio_ms=self.total // 32)
            if self.transcript is None:
                self.audio.put_nowait(None)
            elif not self.transcript.done():
                self.transcript.set_result("")
