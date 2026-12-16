"""统一模型客户端，共享 HTTP 连接、引擎配置和语音缓存。"""

from collections import OrderedDict

from .asr import ASRMixin, ASR_END, asr_start, send_asr_pcm
from .errors import ProviderError
from .llm import LLMMixin, CLAUSE_END, MAX_SENTENCE_CHARS, SENTENCE_END
from .render import RenderMixin, RenderedVideo, decode_video
from .tts import TTSMixin


class Providers(ASRMixin, LLMMixin, TTSMixin, RenderMixin):
    """封装模型服务协议，将返回值转换为对话流程使用的文本、PCM 和视频帧。"""

    def __init__(self, http, settings):
        self.http = http
        self.settings = settings
        self.tts_cache = OrderedDict()
