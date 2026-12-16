"""兼容原模块路径，实际实现见 media/connection.py。"""

import sys

from .media import connection as _impl

sys.modules[__name__] = _impl
