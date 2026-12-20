"""模型客户端共用 HTTP 连接池，各语音引擎独立缓存合成结果。

功能：组合 ASR/LLM/TTS/Renderer 四个客户端，共用 HTTP 连接池。
上游：api/app.py。
下游：providers/asr_client.py、llm_client.py、tts_client.py、renderer_client.py。
"""

from .asr_client import ASRClient  # 项目内：ASR 客户端 ASRClient
from .llm_client import LLMClient  # 项目内：LLM 客户端 LLMClient
from .renderer_client import RendererClient  # 项目内：Renderer 客户端 RendererClient
from .tts_client import TTSClient  # 项目内：TTS 客户端 TTSClient


class ModelClients:
    """一组模型客户端，按语音引擎创建，供多个会话复用。"""

    # 一组客户端复用同一个 aiohttp.ClientSession 连接池；每个语音引擎单独实例化配置和 TTS 缓存
    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        # 以下四种服务分别负责识别、生成文字、合成声音和视频渲染
        self.asr = ASRClient(http, settings)
        self.llm = LLMClient(http, settings)
        self.tts = TTSClient(http, settings)
        self.renderer = RendererClient(http, settings)
