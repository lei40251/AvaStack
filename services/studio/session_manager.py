"""兼容原模块路径，实际实现见 session/manager.py。"""

import sys

from .session import manager as _impl

sys.modules[__name__] = _impl
