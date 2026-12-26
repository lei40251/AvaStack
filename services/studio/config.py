# 从环境变量和只读密钥目录构造不可变运行配置
# 启动时校验关键参数；TURN 临时凭据由共享密钥签名，配置对象供会话与服务适配器共用
"""Studio 运行配置：不可变 Settings 的定义与加载。

功能：定义不可变运行配置 Settings，从环境变量与密钥目录加载，并在启动时校验关键参数。
上游：api/app.py、api/avatar.py、renderer/wav2lip_renderer.py。
下游：Python 标准库（os、pathlib、hmac 等）。
"""

import base64  # 标准库 base64：Base64 编解码
import hashlib  # 标准库 hashlib：哈希摘要
import hmac  # 标准库 hmac：HMAC 签名（TURN 临时凭据）
import os  # 标准库 os：环境变量与系统接口
import time  # 标准库 time：时间函数
from dataclasses import dataclass, field  # 标准库 dataclasses：数据类
from ipaddress import IPv4Address
from pathlib import Path  # 标准库 pathlib：文件路径

# 32 ×1024² 字节即32MiB，限制上传图片或视频的请求体
AVATAR_UPLOAD_MAX = 32 * 1024 * 1024


# 不可变运行设置；字段由 load 统一解析，避免各会话自行读取环境变量
# @dataclass 根据字段生成构造函数，frozen=True 禁止运行时直接改字段；变更配置用 replace 创建新实例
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
    # 实时 Renderer WebSocket 地址及下行视频发送时间补偿，单位毫秒
    direct_render_url: str = ""
    direct_video_delay_ms: int = 55
    # 是否展示 Demo 双模式切换，以及对话回复是否使用实时 Renderer 流水线
    demo_mode_picker: bool = False
    render_reply_streaming: bool = True
    # 可选的两种额外语音合成服务，空字符串代表没有配置
    tts_moss_url: str = ""
    tts_kokoro_url: str = ""
    # 同一 Studio 进程接纳的会话总数，包含协商和释放中的连接。
    max_sessions: int = 4
    # 端口 0 关闭 SIP；静态中继不需要账号，注册凭据不写入配置日志。
    sip_registration: dict | None = field(default=None, repr=False)
    sip_port: int = 0
    # SIP 本地 UDP 监听地址和唯一获准对端地址；sip_srtp 控制是否启用 SDES-SRTP
    sip_bind: str = "127.0.0.1"
    sip_peer: str = "127.0.0.1"
    sip_srtp: bool = False
    # HTTP 服务监听地址，默认仅允许本机访问。
    bind_host: str = "127.0.0.1"

    # 读取环境变量和密钥文件，校验范围后一次性创建运行配置
    # classmethod 的第一个参数 cls 代表 Settings 类，因此可由 load 创建并返回新的配置实例
    @classmethod
    def load(cls, *, sip_env=None):
        secrets = Path(os.getenv("STUDIO_SECRETS_DIR", "/run/studio-secrets"))

        # 读取挂载密钥并去掉首尾空白；文件不存在时返回空字符串
        def secret(name):
            file = secrets / name
            return file.read_text(encoding="utf-8").strip() if file.exists() else ""

        # 环境变量均是字符串，布尔开关只把精确的 1 识别为 True；rstrip 去掉末尾的 URL 斜杠
        origin = os.getenv("STUDIO_ORIGIN", "").rstrip("/")
        turn_url = os.getenv("TURN_URL", "")
        # 没有设置时 None 表示继承浏览器的 TURN，显式空字符串表示服务端禁用 TURN
        server_turn_url = os.getenv("STUDIO_SERVER_TURN_URL")
        browser_ice_relay_only = os.getenv("STUDIO_ICE_RELAY_ONLY") == "1"
        # 仅使用 relay 时必须配置 TURN，否则浏览器无法产生可用中继候选
        if browser_ice_relay_only and not turn_url:
            raise ValueError("STUDIO_ICE_RELAY_ONLY requires TURN_URL")
        # 只有任何一侧使用 TURN 才需要读取共享密钥；缺少必要凭据在启动时直接失败
        needs_turn = turn_url or server_turn_url
        turn_secret = secret("turn_secret") if needs_turn else ""
        if needs_turn and not turn_secret:
            # 说明：配置了 TURN_URL 就必须挂载 turn_secret 共享密钥
            raise ValueError("TURN_URL requires the mounted turn_secret")
        sip = load_sip_config(sip_env)
        # 把环境字符串转换成 int 后校验范围，Python 的链式比较 0 <= x <= 32 表示同时满足两个边界
        max_sessions = int(os.getenv("STUDIO_MAX_SESSIONS", "4"))
        if max_sessions < 1:
            # 说明：STUDIO_MAX_SESSIONS 必须是正整数
            raise ValueError("STUDIO_MAX_SESSIONS must be positive")
        cache_size = int(os.getenv("STUDIO_TTS_CACHE_SIZE", "0"))
        if not 0 <= cache_size <= 32:
            # 说明：STUDIO_TTS_CACHE_SIZE 必须在 0 到 32 之间
            raise ValueError("STUDIO_TTS_CACHE_SIZE must be between 0 and 32")
        max_audio_seconds = int(os.getenv("STUDIO_TTS_MAX_AUDIO_SECONDS", "15"))
        if not 1 <= max_audio_seconds <= 60:
            # 说明：STUDIO_TTS_MAX_AUDIO_SECONDS 必须在 1 到 60 之间
            raise ValueError("STUDIO_TTS_MAX_AUDIO_SECONDS must be between 1 and 60")
        opus_packet_loss = int(os.getenv("STUDIO_OPUS_PACKET_LOSS", "10"))
        if not 1 <= opus_packet_loss <= 100:
            # 说明：STUDIO_OPUS_PACKET_LOSS 必须在 1 到 100 之间
            raise ValueError("STUDIO_OPUS_PACKET_LOSS must be between 1 and 100")
        direct_video_delay_ms = int(os.getenv("STUDIO_DIRECT_VIDEO_DELAY_MS", "55"))
        if not 0 <= direct_video_delay_ms <= 80:
            # 说明：STUDIO_DIRECT_VIDEO_DELAY_MS 必须在 0 到 80 之间
            raise ValueError("STUDIO_DIRECT_VIDEO_DELAY_MS must be between 0 and 80")
        # TTS 产出的 PCM 采样率必须落在当前媒体编码器支持的列表
        rate = int(os.getenv("TTS_SAMPLE_RATE", "22050"))
        if rate not in (16000, 22050, 24000, 32000, 44100, 48000):
            # 说明：不支持的 TTS_SAMPLE_RATE 采样率
            raise ValueError("Unsupported TTS_SAMPLE_RATE")
        # LLM 地址统一去掉末尾斜杠，后续适配器直接追加 /chat/completions
        llm_url = os.getenv(
            "LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        llm_key = secret("qwen_api_key")
        # 使用 DashScope 云接口时必须由 Secret 提供 API 密钥，本地兼容模型允许空密钥
        if "dashscope.aliyuncs.com" in llm_url and not llm_key:
            raise ValueError("DashScope requires the mounted qwen_api_key")
        # 将校验后的变量和剩余环境配置组装成不可变 Settings，整个应用共享
        return cls(
            bind_host=os.getenv("STUDIO_BIND_HOST", cls.bind_host),
            port=int(os.getenv("STUDIO_PORT", "29400")),
            max_sessions=max_sessions,
            **sip,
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
            direct_render_url=os.getenv("STUDIO_DIRECT_RENDER_URL", "").strip(),
            direct_video_delay_ms=direct_video_delay_ms,
            demo_mode_picker=os.getenv("STUDIO_DEMO_MODE_PICKER") == "1",
            render_reply_streaming=os.getenv("STUDIO_RENDER_REPLY_STREAMING", "1")
            == "1",
            tts_moss_url=os.getenv("STUDIO_TTS_MOSS_URL", "").strip().rstrip("/"),
            tts_kokoro_url=os.getenv("STUDIO_TTS_KOKORO_URL", "").strip().rstrip("/"),
        )

    # 为浏览器或 Studio 的 ICE 连接生成 TURN 服务器列表
    # 按浏览器或服务端用途选择 TURN 地址，并签发一小时有效的临时凭据
    def ice_servers(self, session_id, *, server=False):
        # 未设置服务端地址时复用浏览器的 TURN 地址，显式空值关闭服务端 TURN。
        url = self.turn_url
        if server and self.server_turn_url is not None:
            url = self.server_turn_url
        # 地址为空表示无需 TURN；返回空列表仍允许 ICE 使用本地候选方式建立连接
        if not url:
            return []
        # 使用 coturn 的共享密钥签发一小时有效的凭据。
        # 用户名携带过期 Unix 秒时间戳和用途标识；TURN 服务可用同一共享密钥验证
        username = f"{int(time.time()) + 3600}:{session_id}"
        # 用 HMAC-SHA1 签名用户名，digest 得到原始字节，再转成浏览器需要的 Base64 凭据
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


def load_sip_config(path=None):
    """仅 Studio 入口传入项目 .env，进程环境变量优先。"""
    path = Path(path) if path else None
    values = {}
    # 只解析本机 SIP 的单行设置，不向其他 Demo 或 WebRTC 进程注入环境变量。
    if path and path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, raw = line.strip().partition("=")
            key = key.strip()
            if not sep or not key.startswith("STUDIO_SIP_"):
                continue
            raw = raw.strip()
            if raw.startswith(("'", '"')):
                end = raw.rfind(raw[0])
                suffix = raw[end + 1:].strip()
                if end < 1 or (suffix and not suffix.startswith("#")):
                    raise ValueError(f"{key} 引号未闭合")
                raw = raw[1:end].replace("\\" + raw[0], raw[0])
            else:
                raw = raw.partition(" #")[0].rstrip()
            values[key] = raw

    def value(name, default=None):
        key = "STUDIO_SIP_" + name
        item = os.getenv(key, values.get(key, default))
        if default is None and not (item and item.strip()):
            raise ValueError(f"请配置 {key}")
        return item

    def number(name):
        raw = value(name)
        if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 65535:
            raise ValueError(f"STUDIO_SIP_{name} 应为 1 到 65535 的整数")
        return int(raw)

    def enabled(name):
        flag = value(name, "0")
        if flag not in ("0", "1"):
            raise ValueError(f"STUDIO_SIP_{name} must be 0 or 1")
        return flag == "1"

    port = int(value("PORT", "0"))
    config = dict(sip_port=port, sip_srtp=enabled("SRTP"))
    if not port:
        return config
    if not 1 <= port <= 65535:
        raise ValueError("STUDIO_SIP_PORT 应为 0 到 65535 的整数")
    # 旧部署只指定端口和对端时保持静态 Trunk，不读取账号和 TURN 密码。
    register = enabled("REGISTER")
    peer = str(IPv4Address(value("HOST") if register else value("PEER", "127.0.0.1")))
    bind = value("BIND", "127.0.0.1")
    if bind == "auto":
        import socket
        # UDP connect 仅查询系统路由，不发送数据。
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((peer, 5060))
            bind = route.getsockname()[0]
    config.update(sip_bind=str(IPv4Address(bind)), sip_peer=peer)
    if not register:
        return config

    sip = {
        "host": peer, "port": number("SERVER_PORT"),
        "domain": value("DOMAIN"), "username": value("USERNAME"),
        "auth_username": value("AUTH_USERNAME"), "password": value("PASSWORD"),
        "expires": number("EXPIRES"),
    }
    if not sip["username"].isascii() or not sip["username"].isdigit():
        raise ValueError("STUDIO_SIP_USERNAME 应为数字分机号")
    # 沿用 RTCIceServer 的参数名和 URI 解析规则，SIP 中继只支持 UDP。
    from aiortc.rtcicetransport import parse_stun_turn_uri

    urls = value("TURN_URLS").strip()
    try:
        uri = parse_stun_turn_uri(urls)
    except ValueError as exc:
        raise ValueError("STUDIO_SIP_TURN_URLS 应为 turn:主机:端口?transport=udp") from exc
    if uri["scheme"] != "turn" or uri["transport"] != "udp" or not 1 <= uri["port"] <= 65535:
        raise ValueError("STUDIO_SIP_TURN_URLS 仅支持 UDP TURN，端口范围 1 到 65535")
    turn = {
        "server": (uri["host"], uri["port"]),
        "username": value("TURN_USERNAME"), "credential": value("TURN_CREDENTIAL"),
        "refresh_seconds": number("TURN_REFRESH_SECONDS"),
    }
    config["sip_registration"] = {**sip, "turn": turn}
    return config
