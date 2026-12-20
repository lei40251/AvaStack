"""每条视频轨独立控制分片节奏、重传和自动 FEC。时间均为单调时钟秒。

功能：每条视频轨独立的分片节奏、重传与自动 FEC 控制。
上游：rtc/extended_media.py、sip/media.py。
下游：无项目内导入。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import sys  # 标准库 sys：解释器与模块路径
from collections import OrderedDict  # 标准库 collections：容器类型
from time import perf_counter, sleep  # 标准库 time：时间函数


# 在阻塞工作线程中按高精度计时器等到绝对发送截止点
def _wait_until(deadline):
    remaining = deadline - perf_counter()
    if remaining > 0:
        sleep(remaining)


# Windows 使用线程池避免事件循环把毫秒级视频发送间隔合并到更长的等待；其它平台直接异步等待
async def _wait(deadline, delay):
    if sys.platform == "win32":
        # Windows 的事件循环计时器可能将毫秒级等待合并为约 16 ms。
        # 复用线程池的高精度 sleep，排队已超时就直接返回，不阻塞音频或反馈。
        await asyncio.to_thread(_wait_until, deadline)
    else:
        await asyncio.sleep(delay)


# 每个视频发送器拥有自己的节流、RTX 历史、纠错保护及统计状态，与音频轨独立
class VideoSendPolicy:
    # 每帧最多用 15 ms 分散发送，迟到时直接追赶，不跨帧累积发送队列。
    SPAN = 0.015
    # RETRY_BURST 是重传突发允许的字节数量，HISTORY 限制保留最近256包的发送记录
    RETRY_BURST = 7500
    HISTORY = 256

    def __init__(self, automatic, request_keyframe=None):
        self.automatic = automatic
        self.request_keyframe = request_keyframe
        self.last_refresh = float("-inf")
        # bitrate 是比特/秒，rate 是换算后的字节/秒
        self.bitrate = 1000000
        self.rate = self.bitrate / 8
        self.due = self.deadline = 0.0
        # OrderedDict 记保存发送序号、时间、重传次数等字段；credit 类似可逐步补充的重传令牌
        self.history = OrderedDict()
        self.credit = self.RETRY_BURST
        self.updated = perf_counter()
        # 负无穷表示尚无反馈/保护窗口；预算与 encode_due 控制编码侧是否需要跳帧
        self.feedback_at = self.protect_until = self.strong_until = float("-inf")
        self.stats = dict(paced_packets=0, pacing_ms=0, max_frame_wait_ms=0,
                          retransmitted=0, retry_expired=0, retry_duplicate=0, retry_limited=0,
                          recovery_keyframes=0, skipped_before_encode=0)
        self.budget_until = self.encode_due = self.budget = 0
        self.skipped = 0
        self.wait_ms = 0

    # 网络预算临时不足时仅允许编码前舍弃原始视频帧，保护已编码参考链并最多连续跳过两帧
    def skip_frame(self):
        # 只在编码前丢弃原始帧，避免破坏参考链。最多跳过两帧，时间戳由原轨道提供。
        now = perf_counter()
        # 调用点在读取下一帧之前，预留一个 25 fps 输入时隙，避免小帧也被跳过。
        if now < self.budget_until and now + 0.040 < self.encode_due and self.skipped < 2:
            self.skipped += 1
            self.stats["skipped_before_encode"] += 1
            return True
        self.skipped = 0
        return False

    # 估算本帧 payload 加 RTP 开销后的发送字节量，以目标码率和帧内15ms时间窗计算节拍
    def start_frame(self, payloads, bitrate):
        self.bitrate = max(64000, bitrate or 1000000)
        size = sum(len(payload) + 32 for payload in payloads)
        self.rate = max(self.bitrate * 1.5 / 8, size / self.SPAN)
        # Windows Python 3.12 的 monotonic 在同一系统时钟刻度内可能不变。
        self.due = perf_counter()
        # 有临时网络预算时累积预计编码截止时间，并限制最大延迟避免无限排队
        if self.due < self.budget_until and self.budget:
            self.encode_due = min(self.due + 0.14, max(self.due - 0.04, self.encode_due) + size * 8 / self.budget)
        else:
            self.encode_due = self.due
        self.deadline = self.due + self.SPAN
        self.wait_ms = 0

    # 每发送一个 RTP 分片，依据上次 due 与本帧 deadline 等待必要时长
    async def pace(self, size):
        # 仅由视频发送协程等待。保留小于 1 ms 的欠额，合并到下一次等待。
        now = perf_counter()
        deadline = min(self.due, self.deadline)
        delay = deadline - now
        if delay >= 0.001:
            await _wait(deadline, delay)
            waited = (perf_counter() - now) * 1000
            self.wait_ms += waited
            self.stats["paced_packets"] += 1
            self.stats["pacing_ms"] = round(self.stats["pacing_ms"] + waited, 3)
            self.stats["max_frame_wait_ms"] = max(self.stats["max_frame_wait_ms"], round(self.wait_ms, 3))
        # 累计当前包大小除以发送速率，得到下一包计划的发送时间
        self.due += size / self.rate

    # 只保留最近待重传相关信息，记录媒体包与非媒体包的区别
    def remember(self, sequence, *, media=True):
        self.history[sequence] = (perf_counter(), None, 0, media)
        if len(self.history) > self.HISTORY:
            self.history.popitem(last=False)

    # 收到丢包反馈后维持基础纠错1.5秒；丢包率至少8%则短时间增强保护
    def feedback(self, loss):
        # 降档需经过一段无损时间，避免小批次 TWCC 零丢包立即覆盖 RTCP 丢包。
        now = perf_counter()
        self.feedback_at = now
        if loss > 0:
            self.protect_until = now + 1.5
        if loss >= 0.08:
            self.strong_until = now + 0.7

    # 根据手动/自动模式、拥塞预算及最近反馈选择0、1或2组冗余
    def parity_rows(self, loss):
        # 手选模式保持原有保护。自动模式缺反馈时保留基础保护。
        if not self.automatic:
            return 2 if loss >= 0.08 else 1
        now = perf_counter()
        if now < self.budget_until:
            return 1
        if now < self.strong_until:
            return 2
        if now < self.protect_until or now - self.feedback_at > 3:
            return 1
        return 0

    # RTX 重传准入：按包历史、时效、次数、请求间隔和网络预算决定是否立即允许
    def allow_retry(self, sequence, size, rtt):
        # aiortc 在 RTCP 接收协程逐个处理 NACK。只做准入，不在这里睡眠或排队。
        now = perf_counter()
        entry = self.history.get(sequence)
        if entry is None:
            self.stats["retry_expired"] += 1
            return False
        # 已超过500ms或4次尝试的包不再重传；媒体参考链损坏时限制关键帧刷新频率
        sent, last, attempts, media = entry
        if now - sent > 0.5 or attempts >= 4:
            # 对端仍在等无法再补的参考帧。每秒最多请求一次刷新，旧缺口不能反复触发。
            if media and self.request_keyframe and sent >= self.last_refresh and now - self.last_refresh >= 1:
                self.request_keyframe()
                self.last_refresh = now
                self.stats["recovery_keyframes"] += 1
            self.stats["retry_expired"] += 1
            return False
        # RTT 为往返时延；冷却窗口限制重复 NACK 短时间内反复请求同一包
        cooldown = max(0.015, min(rtt if rtt is not None else 0.035, 0.15))
        if last is not None and now - last < cooldown:
            self.stats["retry_duplicate"] += 1
            return False
        self.protect_until = now + 1.5
        # 允许一次短突发，随后按目标视频码率的 25% 补充重传预算。
        # 按视频目标码率的一部分补充令牌预算并限制突发量；预算不足直接拒绝重传而不睡眠
        self.credit = min(self.RETRY_BURST, self.credit + (now - self.updated) * self.bitrate / 32)
        self.updated = now
        if size > self.credit:
            self.stats["retry_limited"] += 1
            return False
        self.credit -= size
        # 成功消耗预算后更新最后重传时间与尝试计数
        self.history[sequence] = (sent, now, attempts + 1, media)
        self.stats["retransmitted"] += 1
        return True
