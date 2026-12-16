"""兼容原模块路径，实际实现见 media/echo.py。"""

import sys

from .media import echo as _impl

sys.modules[__name__] = _impl
