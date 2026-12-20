"""按媒体源对比两次 RTP 计数快照。

功能：对比前后两次 RTP 计数快照，按媒体源算出增量。
上游：diagnostics/trace.py。
下游：Python 标准库。
"""

from collections import Counter  # 标准库 collections：容器类型
from operator import itemgetter  # 标准库 operator：取值函数

# 选取 RTP 中可累加的包计数；itemgetter 组合 report 类型、媒体类型及 SSRC 作为流标识
RTP_COUNTERS = ("packetsSent", "packetsReceived", "packetsLost")
RTP_KEY = itemgetter("type", "kind", "ssrc")


def rtp_delta(start, end):
    """RTCP 报告源可由音视频共用。两端都能唯一定位的流才计算差值。"""
    # 把开始阶段统计变成按流查询的索引，同时用 Counter 统计标识出现次数
    before = {RTP_KEY(row): row for row in start}
    start_counts = Counter(map(RTP_KEY, start))
    end_counts = Counter(map(RTP_KEY, end))
    result = []
    # 逐个使用结束快照定位起始时同一媒体流
    for row in end:
        key = RTP_KEY(row)
        delta = {name: row[name] for name in ("type", "kind", "ssrc")}
        # 只有前后都唯一存在的相同标识才算差值，避免音频与视频或多个远端报告误混
        if start_counts[key] == end_counts[key] == 1:
            baseline = before[key]
            # 字典推导式只计算两份记录都存在的计数字段
            counters = {k: row[k] - baseline[k] for k in RTP_COUNTERS if k in row and k in baseline}
            # 收发总数回退意味着基线不再可靠。迟到包可能单独使累计丢包数减少。
            if counters.get("packetsSent", 0) >= 0 and counters.get("packetsReceived", 0) >= 0:
                delta.update(counters)
        # 即使无法可靠计算差值也保留流标识，方便诊断显示
        result.append(delta)
    return result
