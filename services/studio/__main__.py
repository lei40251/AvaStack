"""兼容原模块路径，实际实现见 api/app.py。"""

import sys

from .api import app as _impl

if __name__ == "__main__":
    _impl.main()
else:
    sys.modules[__name__] = _impl
