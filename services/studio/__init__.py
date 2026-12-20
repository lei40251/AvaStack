"""Studio 服务包。python -m studio 通过 __main__.py 启动 api.app。

功能：标记 studio 为 Python 包，说明服务入口（python -m studio → __main__.py）。
上游：所有 import studio / from studio... import ... 的调用方。
下游：__main__.py → api/app.py。
"""
