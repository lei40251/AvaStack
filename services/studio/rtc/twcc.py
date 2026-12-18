# 传输级序号、TWCC 反馈报文与窗口带宽估算
# 到达时间以 250 微秒差值编码；接收反馈去重后按丢包和延迟趋势调整实际视频编码器目标码率
"""Transport-wide feedback, acknowledged throughput and video rate control."""

import struct
import time
from collections import OrderedDict
from statistics import median


# 按 RTCP 公共头中的长度拆出复合报文，检查版本与截断情况
def rtcp_parts(data):
    pos = 0
    while pos < len(data):
        if pos + 4 > len(data) or data[pos] >> 6 != 2:
            raise ValueError("Invalid RTCP header")
        end = pos + 4 + struct.unpack_from("!H", data, pos + 2)[0] * 4
        if end > len(data):
            raise ValueError("Truncated RTCP")
        yield data[pos:end]
        pos = end


# 把有界序号窗口中的到达时间编码为 TWCC 状态块及 250 微秒差值
def feedback_pack(arrivals, base, end, sender, count):
    total = (end - base) & 65535
    if not 0 < total <= 512:
        raise ValueError("Invalid TWCC report window")
    first = next((arrivals[(base + i) & 65535] for i in range(total) if (base + i) & 65535 in arrivals), None)
    if first is None:
        return b""
    reference = int(first // 0.064)
    previous = reference * 0.064
    statuses, deltas = [], bytearray()
    for i in range(total):
        received = arrivals.get((base + i) & 65535)
        if received is None:
            statuses.append(0)
            continue
        delta = round((received - previous) / 0.00025)
        previous += delta * 0.00025
        if not -32768 <= delta <= 32767:
            raise ValueError("TWCC delta out of range")
        statuses.append(1 if 0 <= delta <= 255 else 2)
        deltas += struct.pack("!B", delta) if statuses[-1] == 1 else struct.pack("!h", delta)
    chunks = bytearray()
    for start in range(0, total, 7):
        chunk = 0xC000
        for i, status in enumerate(statuses[start : start + 7]):
            chunk |= status << (12 - 2 * i)
        chunks += struct.pack("!H", chunk)
    payload = (
        struct.pack("!IIHH", sender, 0, base, total)
        + (reference & 0xFFFFFF).to_bytes(3, "big")
        + bytes([count & 255])
        + chunks
        + deltas
    )
    payload += b"\0" * (-len(payload) % 4)
    return struct.pack("!BBH", 0x8F, 205, len(payload) // 4) + payload


# 解析 TWCC 的运行长度或状态向量块，恢复每个序号的到达时间或丢失标记
def feedback_unpack(raw):
    if len(raw) < 20 or raw[0] & 31 != 15 or raw[1] != 205:
        raise ValueError("Not TWCC")
    base, total = struct.unpack_from("!HH", raw, 12)
    if total > 4096:
        raise ValueError("TWCC window too large")
    reference = int.from_bytes(raw[16:19], "big") * 0.064
    statuses, pos = [], 20
    while len(statuses) < total:
        if pos + 2 > len(raw):
            raise ValueError("Truncated TWCC status")
        chunk = struct.unpack_from("!H", raw, pos)[0]
        pos += 2
        if not chunk & 0x8000:
            symbol = (chunk >> 13) & 3
            run = chunk & 8191
            if not run:
                raise ValueError("Empty TWCC run")
            statuses.extend([symbol] * min(run, total - len(statuses)))
        elif chunk & 0x4000:
            statuses.extend((chunk >> (12 - 2 * i)) & 3 for i in range(7))
        else:
            statuses.extend((chunk >> (13 - i)) & 1 for i in range(14))
    result = []
    stamp = reference
    for i, status in enumerate(statuses[:total]):
        if status == 3:
            raise ValueError("Reserved TWCC status")
        if status:
            size = 1 if status == 1 else 2
            if pos + size > len(raw):
                raise ValueError("Truncated TWCC delta")
            delta = int.from_bytes(raw[pos : pos + size], "big", signed=status == 2)
            pos += size
            stamp += delta * 0.00025
            result.append(((base + i) & 65535, stamp))
        else:
            result.append(((base + i) & 65535, None))
    return result


# 维护单个 transport 的收发历史、反馈去重与目标码率
class TwccState:
    def __init__(self, emit):
        self.emit = emit
        self.sent = OrderedDict()
        self.arrivals = {}
        self.next_seq = 0
        self.base = None
        self.feedback_count = 0
        self.last_report = time.monotonic()
        self.target = 1000000
        self.last_loss = 0.0
        self.loss_samples = 0
        self.last_adjust = 0
        self.seen_feedback = OrderedDict()
        self.window = OrderedDict()
        self.last_arrival = None
        self.ack_rate = 0
        self.last_change = self.last_congestion = float("-inf")
        self.recovery_target = 0
        self.bad_windows = 0
        self.video_budget = 0
        self.budget_until = 0

    # 分配回绕的传输级序号，并记录发送时间和包长用于匹配反馈
    def sent_packet(self, size, *, primary_video=True):
        seq = self.next_seq
        self.next_seq = (seq + 1) & 65535
        self.sent[seq] = (time.perf_counter(), size, primary_video)
        while len(self.sent) > 4096:
            self.sent.popitem(last=False)
        return seq

    # 记录首次到达时间，过滤旧窗口并在跨度过大时重建反馈基线
    def received(self, seq):
        if self.base is None:
            self.base = seq
        delta = (seq - self.base) & 65535
        if delta >= 32768:
            return
        if delta >= 512:
            self.base = seq
            self.arrivals.clear()
        self.arrivals.setdefault(seq, time.perf_counter())

    # 保留末尾三个序号等待乱序，其余窗口生成反馈并推进报告起点
    def report(self, sender):
        if self.base is None or not self.arrivals:
            return b""
        furthest = max((s - self.base) & 65535 for s in self.arrivals)
        # Hold the last 3 sequence numbers for modest network reordering
        total = furthest - 2
        if total <= 0:
            return b""
        end = (self.base + min(total, 512)) & 65535
        packet = feedback_pack(self.arrivals, self.base, end, sender, self.feedback_count)
        self.feedback_count = (self.feedback_count + 1) & 255
        for i in range((end - self.base) & 65535):
            self.arrivals.pop((self.base + i) & 65535, None)
        self.base = end
        self.last_report = time.monotonic()
        return packet

    # 合并多个反馈窗口。发送端与接收端的时钟原点独立，只比较相对变化。
    def _estimate(self):
        samples = list(self.window.values())
        span = samples[-1][0] - samples[0][0]
        received = [s for s in samples if s[1] is not None]
        loss = 1 - len(received) / len(samples)
        trend = 0
        primary = round(8 * sum(s[2] for s in samples[1:] if s[3]) / span) if span >= 0.15 else 0
        if len(received) >= 4 and span >= 0.15:
            # 吞吐按较长时间跨度计算，避免确认集中返回时高估可用带宽。
            arrivals = [s[1] for s in received]
            duration = max(span, max(arrivals) - min(arrivals))
            rate = 8 * sum(s[2] for s in received[1:]) / duration
            self.ack_rate = round(rate if not self.ack_rate else 0.6 * self.ack_rate + 0.4 * rate)
            delays = [arrival - sent for sent, arrival, _, _ in received]
            width = max(1, len(delays) // 4)
            trend = median(delays[-width:]) - median(delays[:width])
        return span, loss, trend, primary

    def _adjust(self, encoders, now):
        span, loss, trend, primary = self._estimate()
        current = encoders[0].target_bitrate
        target = current
        mode = "hold"
        warm = span >= 0.25 and len(self.window) >= 8
        severe = loss >= 0.18 and len(self.window) >= 8
        bad = warm and (loss >= 0.08 or trend > 0.025)
        self.bad_windows = self.bad_windows + 1 if bad else 0
        if severe or self.bad_windows >= 2:
            self.last_congestion = now
            self.recovery_target = max(self.recovery_target, current)
            mode = "congested"
            if now - self.last_change >= 0.45:
                # 首份短反馈只做小幅退让，可靠的吞吐样本到达后再快速收敛。
                target = int(current * 0.85)
                if warm and self.ack_rate:
                    ceiling = (
                        min(current * 0.75, self.ack_rate * 0.65)
                        if severe
                        else min(target, self.ack_rate * 0.78)
                    )
                    target = int(max(current * 0.5, ceiling))
            # 主流实际发送量仍超出预算时，留出音频、重传和校验包余量。
            if warm and self.ack_rate and primary > self.ack_rate * 0.70:
                self.video_budget = max(128000, int(self.ack_rate * 0.56))
                self.budget_until = now + 1.25
        elif (
            warm
            and loss < 0.025
            and trend < 0.012
            and now - self.last_congestion >= 1.2
            and now - self.budget_until >= 0.75
            and now - self.last_change >= 1.0
        ):
            # 恢复时回到拥塞前的工作点。低动态画面无需盲目上探。
            if current < self.recovery_target:
                mode = "recover"
                target = min(self.recovery_target, int(current * 1.40))
            elif primary >= current * 0.70:
                mode = "probe"
                target = int(current * 1.14)
        # 达到预算后若仍有明显丢包，先保持限流，避免立即恢复满帧并再次排队。
        if now < self.budget_until and loss >= 0.05:
            self.budget_until = now + 1.25
        if target != current:
            for encoder in encoders:
                encoder.target_bitrate = target
            if encoders[0].target_bitrate != current:
                self.last_change = now
        # 使用编码器接受的值作为下一次调整起点，避免目标陷入编码器下限以下。
        self.target = encoders[0].target_bitrate
        if self.target >= self.recovery_target and mode != "congested":
            self.recovery_target = 0
        self.emit(
            "twcc.feedback.received",
            packets=len(self.window),
            loss=round(loss, 4),
            delay_trend_ms=round(trend * 1000, 3),
            target_bitrate=self.target,
            effective_bitrates=[e.target_bitrate for e in encoders],
            state=mode,
            ack_bitrate=self.ack_rate,
            primary_bitrate=primary,
            video_budget=self.video_budget if now < self.budget_until else 0,
        )

    def _unwrap(self, arrival):
        # TWCC 的 24 位参考时间按 64 ms 循环。
        period = (1 << 24) * 0.064
        if self.last_arrival is not None:
            arrival += round((self.last_arrival - arrival) / period) * period
        self.last_arrival = arrival
        return arrival

    # 解析成功后才更新去重状态。重叠报告可修正迟到包，但不能重复计算吞吐。
    def consume(self, packet, senders):
        reports = feedback_unpack(packet)
        key = (packet[12:16], packet[19])
        if key in self.seen_feedback:
            return
        self.seen_feedback[key] = True
        while len(self.seen_feedback) > 256:
            self.seen_feedback.popitem(last=False)
        now = time.perf_counter()
        count = missing = 0
        for seq, arrival in reports:
            meta = self.sent.pop(seq, None)
            if meta is None:
                previous = self.window.get(seq)
                if previous and previous[1] is None and arrival is not None:
                    previous[1] = self._unwrap(arrival)
                continue
            if now - meta[0] > 3:
                continue
            sent, size = meta[:2]
            last = next(reversed(self.window.values()))[0] if self.window else sent
            if sent < last:
                continue
            if sent - last > 1:
                self.window.clear()
                self.ack_rate = self.bad_windows = 0
                self.last_arrival = None
            if arrival is not None:
                arrival = self._unwrap(arrival)
            self.window[seq] = [sent, arrival, size, meta[2] if len(meta) > 2 else True]
            while len(self.window) > 4096 or sent - next(iter(self.window.values()))[0] > 0.6:
                self.window.popitem(last=False)
            count += 1
            missing += arrival is None
        if not count:
            return
        self.last_loss = missing / count
        self.loss_samples += 1
        if now - self.last_adjust < 0.2:
            return
        encoders = [
            s._RTCRtpSender__encoder for s in senders if hasattr(s._RTCRtpSender__encoder, "target_bitrate")
        ]
        if not encoders or not any(s[3] for s in self.window.values()):
            return
        self.last_adjust = now
        self._adjust(encoders, now)
