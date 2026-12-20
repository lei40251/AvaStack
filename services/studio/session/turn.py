"""FunASR 单轮识别结果和结束条件。

功能：一轮识别的状态与结束条件（用 Future 承载最终文本）。
上游：session/conversation.py、session/session.py。
下游：diagnostics/trace.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import uuid  # 标准库 uuid：生成唯一 ID

from ..diagnostics.trace import Trace  # 项目内：轮次诊断 Trace

# 16 kHz × 2 字节 × 15 秒，限制单轮输入 PCM 总量
INPUT_LIMIT = 16000 * 2 * 15


class Turn:
    """一轮语音分段的最终文本、结束条件和诊断记录。"""

    # session 是当前会话的 ID；self 表示新建的这一轮 Turn 对象
    def __init__(self, session):
        # 每一轮创建独立 UUID，Trace 记录识别、生成、合成及播放各阶段的诊断信息
        self.trace = Trace(session, uuid.uuid4().hex)
        # Future 是等待将来结果的占位对象；Conversation 会 await，FunASR 的最终分段回调负责 set_result
        self.transcript = asyncio.get_running_loop().create_future()
        # total 是根据识别分段时间戳换算的音频字节数，无可靠时间戳时仍为0
        self.total = 0
        # recording 表示本轮还在等待识别提交，running 表示当前处理协程是否正在执行
        self.recording = True
        self.running = False
        # call_later 立即返回可取消的句柄；15 秒后才调用 self.end 并传入 duration_limit
        # 此计时从 FunASR 创建本轮 Turn 开始，不是整个麦克风连接的寿命
        self.timer = asyncio.get_running_loop().call_later(15, self.end, "duration_limit")

    # 结束当前分段；未收到终稿时解除等待
    def end(self, reason):
        # 幂等检查，已经结束的轮次不重复执行后续清理
        if self.recording:
            self.recording = False
            self.timer.cancel()
            # 进入后续处理状态；16kHz × 每样本2字节 = 每毫秒32字节，用整数除法换算录音时长
            self.trace.status = "processing"
            self.trace.mark("input.end", reason=reason, audio_ms=self.total // 32)
            # 正常终稿由回调提前写入 Future；超时或断开时以空文本结束等待，避免消费协程一直挂起
            if not self.transcript.done():
                self.transcript.set_result("")
