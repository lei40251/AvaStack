"""通过 python -m studio 启动服务。

功能：python -m studio 的入口：调用 api.app.main() 启动服务。
上游：命令行 python -m studio / 容器启动命令。
下游：api/app.py。
"""

# 相对导入：从同一个 studio 包的 api/app.py 取得服务启动函数
from .api.app import main  # 项目内：服务入口 main()

# 只有 python -m studio 直接启动此模块时才调用 main，普通 import 不会启动 HTTP 服务
if __name__ == "__main__":
    main()
