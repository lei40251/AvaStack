# 会话级可复现弱网模拟，默认关闭
# 音频在接收端恢复前丢弃，视频在服务端发送路径丢弃；先保留 50 包预热，再应用随机或突发规则
"""会话级媒体丢包注入，未显式开启时默认关闭

功能：会话级媒体丢包注入（弱网模拟，默认关闭）。
上游：api/webrtc.py。
下游：rtc/opus_receive.py。
"""
import random  # 标准库 random：随机数
from dataclasses import dataclass  # 标准库 dataclasses：数据类

from aiortc.rtp import RtpPacket, is_rtcp  # 第三方 aiortc：WebRTC 协议实现

from .opus_receive import opus_library  # 项目内：Opus 接收与 FEC


# 不可变弱网选项，限定模式、比例、突发长度、随机种子与媒体方向
@dataclass(frozen=True)
# mode=off/random/burst 指不开启/随机丢包/周期突发丢包；target 区分上行音频或下行视频
class UplinkLoss:
    mode: str = "off"
    percent: int = 10
    burst_length: int = 2
    # 固定 seed 让同一组参数可以复现相似的丢包序列
    seed: int = 20261205
    target: str = "audio"

    # 解析外部参数并限制允许字段、类型及取值，缺省输入返回默认选项
    @classmethod
    def parse(cls, value):
        if value is None:
            return cls()
        # 检查输入必须是字典且只允许预定键；集合差集可判断是否出现未知参数
        if not isinstance(value,dict) or set(value)-{"mode","percent","burst_length","seed","target"}:
            raise ValueError("弱网模拟参数无效")
        # **value 将 JSON 字典解包成构造函数的字段，未提供的字段走默认值
        result = cls(**value)
        if result.mode not in ("off","random","burst") or result.target not in ("audio","video","all"):
            raise ValueError("弱网模式或目标无效")
        # 严格判断整数类型，避免 bool 因 Python 继承 int 而被当作合法百分比
        for name,low,high in (("percent",1,50),("burst_length",1,6),("seed",0,0xFFFFFFFF)):
            number = getattr(result,name)
            if type(number) is not int or not low <= number <= high:
                raise ValueError(f"{name} 必须为 {low}–{high} 的整数")
        return result


# 按目标媒体逐轨安装丢包包装，仅覆盖当前连接的相关编码和 SSRC
def configure_uplink_loss(pc, config, diagnostics=None):
    if config.mode == "off":
        return
    # 未启用诊断时 emit 是一个接收任意参数但什么都不做的函数
    emit = diagnostics.event if diagnostics else (lambda *args,**kwargs:None)
    for t in pc.getTransceivers():
        # 根据当前协商的 payloadType 识别音频编码，仅注入上行指定媒体的损失
        if t.kind=="audio" and config.target in ("audio","all"):
            codecs = {c.payloadType:c.mimeType for c in t._codecs
                      if c.mimeType.lower() in ("audio/opus","audio/pcma")}
            if codecs:
                _audio(t.receiver,codecs,config,emit)
        # 视频弱网定位在下行发送器，同时识别媒体 PT 与其 RTX/FEC 补充类型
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
    # 独立随机生成器按会话设置初始化；interval 将期望百分比与连续丢包数换算为突发周期
    rng = random.Random(config.seed)
    interval = max(config.burst_length+1,round(100*config.burst_length/config.percent))
    stats = dict(seen_packets=0,dropped_packets=0,lbrr_packets=0,accepted_lbrr_packets=0)
    finished = False
    emit(prefix+".configured",mode=config.mode,percent=config.percent,burst_length=config.burst_length,
         burst_interval=interval,seed=config.seed,warmup_packets=50)
    # 检查当前包是否进入丢包区间，累计 LBRR 与接收统计并记录被丢序号
    def drop(packet,mime):
        # 先保留50个预热包；随后随机抽样或根据周期位置决定本包是否主动丢失
        index = stats["seen_packets"]
        stats["seen_packets"] += 1
        # LBrr 是 Opus 包里携带的上一帧冗余语音，统计丢失与保留的 LBRR 包用于验证 FEC 效果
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
    # finish 闭包使用 nonlocal 只记录一次统计汇总，防止重复关闭产生重复事件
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
    # 纠错前判定损失，已完成恢复的包带 _repair_delivered 标识，不再重复注入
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
    # RTP 才可能进入视频丢包判定，RTCP 反馈不丢；共享传输上还要匹配当前发送器 SSRC
    async def send(data):
        if not is_rtcp(data):
            packet=RtpPacket.parse(data)
            if packet.ssrc in (sender._ssrc,sender._rtx_ssrc,getattr(sender,"_repair_ssrc",None)) and packet.payload_type in codecs and drop(packet,codecs[packet.payload_type]):
                return
        await original(data)
    async def stop():
        # 发送器停止时无论原始关闭成功还是失败，都会写出弱网测试汇总
        try:
            await original_stop()
        finally:
            finish()
    transport._send_rtp=send
    sender.stop=stop
