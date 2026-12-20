"""会话生命周期、录音轮次与输入限制。

功能：session 子包说明：会话生命周期、录音轮次与输入限制。
上游：导入 session.* 的调用方。
下游：session/session.py。
"""

from .session import Session  # 项目内：会话类 Session

# __all__ 列出包对外公开的名称，供 from studio.session import * 使用
__all__ = ["Session"]
