"""兼容原模块路径，实际实现见 sip/media.py。"""

import sys

from .sip import media as _impl

sys.modules[__name__] = _impl
