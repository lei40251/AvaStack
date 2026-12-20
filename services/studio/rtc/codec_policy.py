# 为单个发送器配置 Opus 带内 FEC，依据对端 Offer 的接收能力启用
# 涉及 aiortc 私有编码器字段，启用时限定 1.15.0 并检查 libopus 是否消费 FEC 参数
"""针对 aiortc 1.15.0 的单发送器编码策略

功能：按对端 Offer 的接收偏好，为单个发送器配置 Opus 带内 FEC。
上游：api/webrtc.py。
下游：第三方 aiortc。
"""

import logging  # 标准库 logging：日志记录
from importlib.metadata import version  # 标准库 importlib.metadata：查询已装包版本

from aiortc.codecs.opus import OpusEncoder  # 第三方 aiortc：WebRTC 协议实现
from aiortc.sdp import SessionDescription  # 第三方 aiortc：WebRTC 协议实现

LOG = logging.getLogger(__name__)


# 从 Offer 提取对端 Opus FEC 接收偏好，逐个配置本连接音频发送器
def configure_audio_senders(pc, offer_sdp, settings, session_id, diagnostics=None):
    # Offer 中的 useinbandfec=1 是远端 Opus 解码器的带内纠错接收偏好
    # 按 SDP 的 MID 建立音频媒体索引，与对应 transceiver 匹配
    remote = {media.rtp.muxId: media for media in SessionDescription.parse(offer_sdp).media
              if media.kind == "audio"}
    for transceiver in pc.getTransceivers():
        if transceiver.kind != "audio":
            continue
        media = remote.get(transceiver.mid)
        # 集合推导式只取双方可能使用的、对端声明能接收 FEC 的 Opus payload type
        fec_pts = {codec.payloadType for codec in media.rtp.codecs
                   if codec.mimeType.lower() == "audio/opus"
                   and str(codec.parameters.get("useinbandfec", 0)) == "1"} if media else set()
        _configure_sender(transceiver.sender, fec_pts, settings, session_id, diagnostics)


# 包装首次发送，在双方条件满足时安装启用带内 FEC 的独立编码器
def _configure_sender(sender, fec_pts, settings, session_id, diagnostics):
    # 保存实例原有方法，而不是全局修改所有 aiortc 编解码器
    original_send = sender.send
    configured = False

    # 闭包包装首次 send；nonlocal 让 configured 在两次调用之间保留和更新
    async def send(parameters):
        nonlocal configured
        if not configured:
            codec = parameters.codecs[0]
            # 只有协商结果为 Opus，远端声明 FEC，且本端配置启用才安装自定义编码器
            opus = codec.mimeType.lower() == "audio/opus"
            peer_fec = opus and codec.payloadType in fec_pts
            enabled = settings.opus_fec and peer_fec
            if enabled:
                # 使用 aiortc 内部属性，因此严格核对依赖版本避免私有 API 不兼容
                if version("aiortc") != "1.15.0":
                    raise RuntimeError("Opus encoder policy requires aiortc==1.15.0")
                encoder = OpusEncoder()
                # voip 指语音优化；预计丢包率影响 Opus 是否在下一包内附带此前音频的 LBRR 信息
                encoder.codec.options = {
                    "application": "voip", "fec": "1",
                    "packet_loss": str(settings.opus_packet_loss),
                }
                # 提前打开 libopus 编码器并检查选项确实被消费，避免配置看起来成功实际上未启用
                encoder.codec.open()
                if any(key in encoder.codec.options for key in ("fec", "packet_loss")):
                    # 说明：libopus 没有接受 FEC 编码器选项（设置未生效）
                    raise RuntimeError("libopus did not consume the FEC encoder options")
                # 替换当前 sender 的私有编码器；其他会话保持自己的编码配置
                sender._RTCRtpSender__encoder = encoder
            fields = {"codec": codec.mimeType, "payload_type": codec.payloadType,
                      "peer_fec": peer_fec, "fec": enabled,
                      "expected_packet_loss": settings.opus_packet_loss if enabled else 0,
                      "encoder_opened": enabled}
            if diagnostics:
                diagnostics.event("audio.encoder.configured", **fields)
            # 说明：会话 %s 的音频编码器配置：%s
            LOG.info("Session %s audio encoder: %s", session_id, fields)
            configured = True
        # 最后调用原始 send，保证 aiortc 正常启动 RTP/RTCP 发送任务
        await original_send(parameters)

    sender.send = send
