"""兼容原模块路径，实际实现见 renderer/direct_renderer.py。"""

import sys

from .renderer import direct_renderer as _impl

if __name__ == "__main__":
    _impl.main()
else:
    sys.modules[__name__] = _impl
