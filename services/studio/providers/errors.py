"""模型服务的统一异常。

功能：定义模型服务统一异常 ProviderError（带业务错误码）。
上游：api/webrtc.py、各 provider 客户端、session/audio_input.py、session/conversation.py。
下游：无项目内导入。
"""


# 统一表示外部模型调用失败的业务异常；继承 RuntimeError，诊断可直接使用其字符串错误码
class ProviderError(RuntimeError):
    pass
