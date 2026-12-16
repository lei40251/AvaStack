# 会话级可复现弱网模拟，默认关闭
# 音频在接收端恢复前丢弃，视频在服务端发送路径丢弃；先保留 50 包预热，再应用随机或突发规则
"""Session-local media loss injection, disabled unless requested"""
import random
from dataclasses import dataclass

from aiortc.rtp import RtpPacket, is_rtcp

from .opus_receive import opus_library


# 不可变弱网选项，限定模式、比例、突发长度、随机种子与媒体方向
@dataclass(frozen=True)
class UplinkLoss:
    mode: str = "off"
    percent: int = 10
    burst_length: int = 2
    seed: int = 20261205
    target: str = "audio"

    # 解析外部参数并限制允许字段、类型及取值，缺省输入返回默认选项
    @classmethod
    def parse(cls, value):
        if value is None:
            return cls()
        if not isinstance(value,dict) or set(value)-{"mode","percent","burst_length","seed","target"}:
            raise ValueError("弱网模拟参数无效")
        result = cls(**value)
        if result.mode not in ("off","random","burst") or result.target not in ("audio","video","all"):
            raise ValueError("弱网模式或目标无效")
        for name,low,high in (("percent",1,50),("burst_length",1,6),("seed",0,0xFFFFFFFF)):
            number = getattr(result,name)
            if type(number) is not int or not low <= number <= high:
                raise ValueError(f"{name} 必须为 {low}–{high} 的整数")
        return result


# 按目标媒体逐轨安装丢包包装，仅覆盖当前连接的相关编码和 SSRC
def configure_uplink_loss(pc, config, diagnostics=None):
    if config.mode == "off":
        return
    emit = diagnostics.event if diagnostics else (lambda *args,**kwargs:None)
    for t in pc.getTransceivers():
        if t.kind=="audio" and config.target in ("audio","all"):
            codecs = {c.payloadType:c.mimeType for c in t._codecs
                      if c.mimeType.lower() in ("audio/opus","audio/pcma")}
            if codecs:
                _audio(t.receiver,codecs,config,emit)
        if t.kind=="video" and config.target in ("video","all"):
            codecs = {c.payloadType:c.mimeType for c in t._codecs
                      if c.mimeType in ("video/VP8","video/H264","video/red","video/ulpfec","video/flexfec-03")}
            for c in t._codecs:
                if c.mimeType=="video/rtx" and c.parameters.get("apt") in codecs:
                    codecs[c.payloadType]=c.mimeType
            if codecs:
                _video(t.sender,codecs,config,emit)


# 建立固定种子的随机数与统计，预热后按随机概率或周期突发规则决定丢包
def _decision(config, emit, prefix):
    rng = random.Random(config.seed)
    interval = max(config.burst_length+1,round(100*config.burst_length/config.percent))
    stats = dict(seen_packets=0,dropped_packets=0,lbrr_packets=0,accepted_lbrr_packets=0)
    finished = False
    emit(prefix+".configured",mode=config.mode,percent=config.percent,burst_length=config.burst_length,
         burst_interval=interval,seed=config.seed,warmup_packets=50)
    # 检查当前包是否进入丢包区间，累计 LBRR 与接收统计并记录被丢序号
    def drop(packet,mime):
        index = stats["seen_packets"]
        stats["seen_packets"] += 1
        lbrr = mime.lower()=="audio/opus" and opus_library().opus_packet_has_lbrr(packet.payload,len(packet.payload))==1
        stats["lbrr_packets"] += int(lbrr)
        lost = index>=50 and (rng.random()<config.percent/100 if config.mode=="random"
                             else (index-50)%interval<config.burst_length)
        if lost:
            stats["dropped_packets"] += 1
            emit(prefix+".injected",mode=config.mode,codec=mime,sequence=packet.sequence_number,
                 ssrc=packet.ssrc,rtp_timestamp=packet.timestamp,lbrr=lbrr)
        else:
            stats["accepted_lbrr_packets"] += int(lbrr)
        return lost
    # 保证停止时只输出一次弱网模拟汇总
    def finish():
        nonlocal finished
        if not finished:
            emit(prefix+".summary",mode=config.mode,**stats)
            finished=True
    return drop,finish,stats


# 在音频修复前提供丢包钩子，已恢复交付的包不再次模拟丢失
def _audio(receiver, codecs, config, emit):
    original, original_stop = receiver._handle_rtp_packet,receiver._RTCRtpReceiver__stop_decoder
    drop,finish,stats = _decision(config,emit,"audio.loss")
    receiver._uplink_loss_stats=stats
    receiver._loss_before_repair=lambda packet: packet.payload_type in codecs and drop(packet,codecs[packet.payload_type])
    async def handle(packet,arrival_time_ms):
        if not getattr(packet,"_repair_delivered",False) and packet.payload_type in codecs and drop(packet,codecs[packet.payload_type]):
            return
        await original(packet,arrival_time_ms=arrival_time_ms)
    def stop():
        original_stop()
        finish()
    receiver._handle_rtp_packet=handle
    receiver._RTCRtpReceiver__stop_decoder=stop


# 在共享发送 transport 上按视频 SSRC 和 PT 过滤，保留音频与 RTCP
def _video(sender, codecs, config, emit):
    transport = sender.transport
    original,original_stop = transport._send_rtp,sender.stop
    drop,finish,stats = _decision(config,emit,"video.loss")
    sender._video_loss_stats=stats
    async def send(data):
        if not is_rtcp(data):
            packet=RtpPacket.parse(data)
            if packet.ssrc in (sender._ssrc,sender._rtx_ssrc,getattr(sender,"_repair_ssrc",None)) and packet.payload_type in codecs and drop(packet,codecs[packet.payload_type]):
                return
        await original(data)
    async def stop():
        try:
            await original_stop()
        finally:
            finish()
    transport._send_rtp=send
    sender.stop=stop
