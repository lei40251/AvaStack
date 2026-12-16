"""通过 python -m studio 启动服务。"""

from .api.app import create_app as create_app
from .api.app import main

if __name__ == "__main__":
    main()
