"""兼容原模块路径，实际实现见 renderer/direct.py。"""

import sys

from .renderer import direct as _impl

sys.modules[__name__] = _impl
