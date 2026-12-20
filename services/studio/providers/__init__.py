"""模型客户端与服务协议。

功能：providers 子包说明：模型客户端与服务协议。
上游：导入 providers.* 的调用方。
下游：providers/model_clients.py。
"""

from .model_clients import ModelClients  # 项目内：模型客户端集合 ModelClients

# __all__ 列出包对外公开的名称，供 from studio.providers import * 使用
__all__ = ["ModelClients"]
