import base64
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    port: int
    origin: str
    asr_url: str
    tts_url: str
    tts_speaker: str
    tts_sample_rate: int
    render_url: str
    llm_url: str
    llm_model: str
    llm_key: str
    turn_url: str
    turn_secret: str
    data_dir: Path
    server_turn_url: str | None = None
    browser_ice_relay_only: bool = False
    tts_cache_size: int = 0
    tts_max_audio_seconds: int = 15
    tts_sentence_streaming: bool = False

    @classmethod
    def load(cls):
        secrets = Path(os.getenv("STUDIO_SECRETS_DIR", "/run/studio-secrets"))

        def secret(name):
            file = secrets / name
            return file.read_text(encoding="utf-8").strip() if file.exists() else ""

        origin = os.getenv("STUDIO_ORIGIN", "").rstrip("/")
        turn_url = os.getenv("TURN_URL", "")
        server_turn_url = os.getenv("STUDIO_SERVER_TURN_URL")
        browser_ice_relay_only = os.getenv("STUDIO_ICE_RELAY_ONLY") == "1"
        if browser_ice_relay_only and not turn_url:
            raise ValueError("STUDIO_ICE_RELAY_ONLY requires TURN_URL")
        needs_turn = turn_url or server_turn_url
        turn_secret = secret("turn_secret") if needs_turn else ""
        if needs_turn and not turn_secret:
            raise ValueError("TURN_URL requires the mounted turn_secret")
        cache_size = int(os.getenv("STUDIO_TTS_CACHE_SIZE", "0"))
        if not 0 <= cache_size <= 32:
            raise ValueError("STUDIO_TTS_CACHE_SIZE must be between 0 and 32")
        max_audio_seconds = int(os.getenv("STUDIO_TTS_MAX_AUDIO_SECONDS", "15"))
        if not 1 <= max_audio_seconds <= 60:
            raise ValueError("STUDIO_TTS_MAX_AUDIO_SECONDS must be between 1 and 60")
        rate = int(os.getenv("TTS_SAMPLE_RATE", "22050"))
        if rate not in (16000, 22050, 24000, 32000, 44100, 48000):
            raise ValueError("Unsupported TTS_SAMPLE_RATE")
        llm_url = os.getenv("LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
        llm_key = secret("qwen_api_key")
        if "dashscope.aliyuncs.com" in llm_url and not llm_key:
            raise ValueError("DashScope requires the mounted qwen_api_key")
        return cls(
            port=int(os.getenv("STUDIO_PORT", "29400")),
            origin=origin,
            asr_url=os.getenv("ASR_URL", "ws://127.0.0.1:11095"),
            tts_url=os.getenv("TTS_URL", "http://127.0.0.1:15000"),
            tts_speaker=os.getenv("TTS_SPEAKER", "中文女"),
            tts_sample_rate=rate,
            render_url=os.getenv("RENDER_URL", "").strip().rstrip("/"),
            llm_url=llm_url,
            llm_model=os.getenv("LLM_MODEL", "qwen-plus"),
            llm_key=llm_key,
            turn_url=turn_url,
            turn_secret=turn_secret,
            data_dir=Path(os.getenv("STUDIO_DATA_DIR", "/data")),
            server_turn_url=server_turn_url,
            browser_ice_relay_only=browser_ice_relay_only,
            tts_cache_size=cache_size,
            tts_max_audio_seconds=max_audio_seconds,
            tts_sentence_streaming=os.getenv("STUDIO_TTS_SENTENCE_STREAMING") == "1",
        )

    def ice_servers(self, session_id, *, server=False):
        # 未设置服务端地址时复用浏览器的 TURN 地址，显式空值关闭服务端 TURN。
        url = self.turn_url
        if server and self.server_turn_url is not None:
            url = self.server_turn_url
        if not url:
            return []
        # 使用 coturn 的共享密钥签发一小时有效的凭据。
        username = f"{int(time.time()) + 3600}:{session_id}"
        signature = hmac.new(self.turn_secret.encode(), username.encode(), hashlib.sha1).digest()
        return [{"urls": url, "username": username,
                 "credential": base64.b64encode(signature).decode("ascii")}]
