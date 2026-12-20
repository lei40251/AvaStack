"""轮次诊断与 RTP 统计。

功能：diagnostics 子包：轮次诊断与 RTP 统计。
上游：导入 diagnostics.* 的调用方。
下游：diagnostics/trace.py、diagnostics/statistics.py。
"""

from .statistics import rtp_delta  # 项目内：RTP 统计差值
from .trace import Trace  # 项目内：轮次诊断 Trace

# __all__ 列出包对外公开的名称，供 from studio.diagnostics import * 使用
__all__ = ["Trace", "rtp_delta"]
