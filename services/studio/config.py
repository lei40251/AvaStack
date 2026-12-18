# 从环境变量和只读密钥目录构造不可变运行配置
# 启动时校验关键参数；TURN 临时凭据由共享密钥签名，配置对象供会话与服务适配器共用
import base64
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from pathlib import Path

AVATAR_UPLOAD_MAX = 32 * 1024 * 1024


# 不可变运行设置；字段由 load 统一解析，避免各会话自行读取环境变量
@dataclass(frozen=True)
class Settings:
    # HTTP 服务监听端口，同时用于本机 Origin 白名单
    port: int
    # 部署入口的允许来源，加载时移除末尾斜杠
    origin: str
    # FunASR WebSocket 接口地址
    asr_url: str
    # 共享表单协议的 TTS HTTP 服务地址
    tts_url: str
    # 提交给 TTS 的 spk_id
    tts_speaker: str
    # 返回裸 PCM 的实际采样率，决定字节时长和音频轨节拍
    tts_sample_rate: int
    # 外部渲染接口地址，空值选择内置循环视频
    render_url: str
    # OpenAI 兼容 API 根地址
    llm_url: str
    # 发送给 LLM 接口的模型标识
    llm_model: str
    # 从 qwen_api_key 密钥文件加载的 API 凭据
    llm_key: str
    # 浏览器连接中继的 TURN 地址
    turn_url: str
    # 用于签发短期 TURN 凭据的共享密钥
    turn_secret: str
    # 轮次日志和 RTC 抓包的根目录
    data_dir: Path
    # 服务端 TURN 覆盖值：None 复用浏览器地址，空字符串禁用
    server_turn_url: str | None = None
    # 浏览器是否仅使用 relay 候选
    browser_ice_relay_only: bool = False
    # 合成结果缓存条数，0 禁用缓存
    tts_cache_size: int = 0
    # 接收音频的最大秒数，限制上游异常输出
    tts_max_audio_seconds: int = 15
    # 按 LLM 增量中的标点分句并流水合成
    tts_sentence_streaming: bool = False
    # 是否写入会话 RTC 信令与明文抓包
    rtc_diagnostics: bool = False
    # 是否安装 Opus 带内 FEC 收发策略
    opus_fec: bool = False
    # 启用 FEC 时给编码器的预期丢包百分比
    opus_packet_loss: int = 10
    # 是否安装 PCMA 接收波形丢包隐藏
    pcma_plc: bool = True
    # 自动模式使用会话级 FunASR 连接及分段回包
    asr_session_streaming: bool = False
    direct_render_url: str = ""
    direct_video_delay_ms: int = 55
    demo_mode_picker: bool = False
    render_reply_streaming: bool = True
    tts_moss_url: str = ""
    tts_kokoro_url: str = ""
    # 同一 Studio 进程接纳的会话总数，包含协商和释放中的连接。
    max_sessions: int = 4
    # 首期 SIP 静态中继，只接收指定 IPv4 对端的 UDP 呼叫。端口 0 表示关闭。
    sip_port: int = 0
    sip_bind: str = "127.0.0.1"
    sip_peer: str = "127.0.0.1"
    sip_srtp: bool = False
    # HTTP 服务监听地址，默认仅允许本机访问。
    bind_host: str = "127.0.0.1"

    # 读取环境变量和密钥文件，校验范围后一次性创建运行配置
    @classmethod
    def load(cls):
        secrets = Path(os.getenv("STUDIO_SECRETS_DIR", "/run/studio-secrets"))

        # 读取挂载密钥并去掉首尾空白；文件不存在时返回空字符串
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
        sip_srtp = os.getenv("STUDIO_SIP_SRTP", "0")
        if sip_srtp not in ("0", "1"):
            raise ValueError("STUDIO_SIP_SRTP must be 0 or 1")
        max_sessions = int(os.getenv("STUDIO_MAX_SESSIONS", "4"))
        if max_sessions < 1:
            raise ValueError("STUDIO_MAX_SESSIONS must be positive")
        cache_size = int(os.getenv("STUDIO_TTS_CACHE_SIZE", "0"))
        if not 0 <= cache_size <= 32:
            raise ValueError("STUDIO_TTS_CACHE_SIZE must be between 0 and 32")
        max_audio_seconds = int(os.getenv("STUDIO_TTS_MAX_AUDIO_SECONDS", "15"))
        if not 1 <= max_audio_seconds <= 60:
            raise ValueError("STUDIO_TTS_MAX_AUDIO_SECONDS must be between 1 and 60")
        opus_packet_loss = int(os.getenv("STUDIO_OPUS_PACKET_LOSS", "10"))
        if not 1 <= opus_packet_loss <= 100:
            raise ValueError("STUDIO_OPUS_PACKET_LOSS must be between 1 and 100")
        direct_video_delay_ms = int(os.getenv("STUDIO_DIRECT_VIDEO_DELAY_MS", "55"))
        if not 0 <= direct_video_delay_ms <= 80:
            raise ValueError("STUDIO_DIRECT_VIDEO_DELAY_MS must be between 0 and 80")
        rate = int(os.getenv("TTS_SAMPLE_RATE", "22050"))
        if rate not in (16000, 22050, 24000, 32000, 44100, 48000):
            raise ValueError("Unsupported TTS_SAMPLE_RATE")
        llm_url = os.getenv(
            "LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        llm_key = secret("qwen_api_key")
        if "dashscope.aliyuncs.com" in llm_url and not llm_key:
            raise ValueError("DashScope requires the mounted qwen_api_key")
        return cls(
            bind_host=os.getenv("STUDIO_BIND_HOST", cls.bind_host),
            port=int(os.getenv("STUDIO_PORT", "29400")),
            max_sessions=max_sessions,
            sip_port=int(os.getenv("STUDIO_SIP_PORT", "0")),
            sip_bind=os.getenv("STUDIO_SIP_BIND", "127.0.0.1"),
            sip_peer=os.getenv("STUDIO_SIP_PEER", "127.0.0.1"),
            sip_srtp=sip_srtp == "1",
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
            rtc_diagnostics=os.getenv("STUDIO_RTC_DIAGNOSTICS") == "1",
            opus_fec=os.getenv("STUDIO_OPUS_FEC") == "1",
            opus_packet_loss=opus_packet_loss,
            pcma_plc=os.getenv("STUDIO_PCMA_PLC", "1") == "1",
            asr_session_streaming=os.getenv("STUDIO_ASR_SESSION_STREAMING") == "1",
            direct_render_url=os.getenv("STUDIO_DIRECT_RENDER_URL", "").strip(),
            direct_video_delay_ms=direct_video_delay_ms,
            demo_mode_picker=os.getenv("STUDIO_DEMO_MODE_PICKER") == "1",
            render_reply_streaming=os.getenv("STUDIO_RENDER_REPLY_STREAMING", "1")
            == "1",
            tts_moss_url=os.getenv("STUDIO_TTS_MOSS_URL", "").strip().rstrip("/"),
            tts_kokoro_url=os.getenv("STUDIO_TTS_KOKORO_URL", "").strip().rstrip("/"),
        )

    # 按浏览器或服务端用途选择 TURN 地址，并签发一小时有效的临时凭据
    def ice_servers(self, session_id, *, server=False):
        # 未设置服务端地址时复用浏览器的 TURN 地址，显式空值关闭服务端 TURN。
        url = self.turn_url
        if server and self.server_turn_url is not None:
            url = self.server_turn_url
        if not url:
            return []
        # 使用 coturn 的共享密钥签发一小时有效的凭据。
        username = f"{int(time.time()) + 3600}:{session_id}"
        signature = hmac.new(
            self.turn_secret.encode(), username.encode(), hashlib.sha1
        ).digest()
        return [
            {
                "urls": url,
                "username": username,
                "credential": base64.b64encode(signature).decode("ascii"),
            }
        ]
