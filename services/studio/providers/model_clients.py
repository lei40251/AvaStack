"""模型客户端共用 HTTP 连接池，各语音引擎独立缓存合成结果。"""

from .asr_client import ASRClient
from .llm_client import LLMClient
from .renderer_client import RendererClient
from .tts_client import TTSClient


class ModelClients:
    """一组模型客户端，按语音引擎创建，供多个会话复用。"""

    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        self.asr = ASRClient(http, settings)
        self.llm = LLMClient(http, settings)
        self.tts = TTSClient(http, settings)
        self.renderer = RendererClient(http, settings)
