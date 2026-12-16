"""兼容原模块路径，实际实现见 avatar/assets.py。"""

import sys

from .avatar import assets as _impl

sys.modules[__name__] = _impl
