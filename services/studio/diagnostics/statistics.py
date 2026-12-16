"""按媒体源对比两次 RTP 计数快照。"""

from collections import Counter
from operator import itemgetter


RTP_COUNTERS = ("packetsSent", "packetsReceived", "packetsLost")
RTP_KEY = itemgetter("type", "kind", "ssrc")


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
