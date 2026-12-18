"""延迟加载 PJSUA2，让单独使用 SIP 媒体模块的环境无需安装信令绑定。"""

from importlib import import_module


def __getattr__(name):
    if name == "SipEndpoint":
        return import_module(".signaling", __name__).SipEndpoint
    raise AttributeError(name)
