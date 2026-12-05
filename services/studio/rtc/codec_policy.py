# 为单个发送器配置 Opus 带内 FEC，依据对端 Offer 的接收能力启用
# 涉及 aiortc 私有编码器字段，启用时限定 1.15.0 并检查 libopus 是否消费 FEC 参数
"""Per-sender encoder policy for aiortc 1.15.0"""

import logging
from importlib.metadata import version

from aiortc.codecs.opus import OpusEncoder
from aiortc.sdp import SessionDescription

LOG = logging.getLogger(__name__)


# 从 Offer 提取对端 Opus FEC 接收偏好，逐个配置本连接音频发送器
def configure_audio_senders(pc, offer_sdp, settings, session_id, diagnostics=None):
    # Opus FEC is a receive preference: the offer describes the remote decoder
    remote = {media.rtp.muxId: media for media in SessionDescription.parse(offer_sdp).media
              if media.kind == "audio"}
    for transceiver in pc.getTransceivers():
        if transceiver.kind != "audio":
            continue
        media = remote.get(transceiver.mid)
        fec_pts = {codec.payloadType for codec in media.rtp.codecs
                   if codec.mimeType.lower() == "audio/opus"
                   and str(codec.parameters.get("useinbandfec", 0)) == "1"} if media else set()
        _configure_sender(transceiver.sender, fec_pts, settings, session_id, diagnostics)


# 包装首次发送，在双方条件满足时安装启用带内 FEC 的独立编码器
def _configure_sender(sender, fec_pts, settings, session_id, diagnostics):
    original_send = sender.send
    configured = False

    async def send(parameters):
        nonlocal configured
        if not configured:
            codec = parameters.codecs[0]
            opus = codec.mimeType.lower() == "audio/opus"
            peer_fec = opus and codec.payloadType in fec_pts
            enabled = settings.opus_fec and peer_fec
            if enabled:
                if version("aiortc") != "1.15.0":
                    raise RuntimeError("Opus encoder policy requires aiortc==1.15.0")
                encoder = OpusEncoder()
                encoder.codec.options = {
                    "application": "voip", "fec": "1",
                    "packet_loss": str(settings.opus_packet_loss),
                }
                # Open before the first encode and reject silently ignored AVOptions
                encoder.codec.open()
                if any(key in encoder.codec.options for key in ("fec", "packet_loss")):
                    raise RuntimeError("libopus did not consume the FEC encoder options")
                sender._RTCRtpSender__encoder = encoder
            fields = {"codec": codec.mimeType, "payload_type": codec.payloadType,
                      "peer_fec": peer_fec, "fec": enabled,
                      "expected_packet_loss": settings.opus_packet_loss if enabled else 0,
                      "encoder_opened": enabled}
            if diagnostics:
                diagnostics.event("audio.encoder.configured", **fields)
            LOG.info("Session %s audio encoder: %s", session_id, fields)
            configured = True
        await original_send(parameters)

    sender.send = send
