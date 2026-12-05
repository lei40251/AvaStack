# 传输级序号、TWCC 反馈报文与保守的码率调整
# 到达时间以 250 微秒差值编码；接收反馈去重后按丢包和延迟趋势调整实际视频编码器目标码率
"""Transport-wide feedback wire format and conservative loss/delay AIMD"""
import struct
import time
from collections import OrderedDict


# 按 RTCP 公共头中的长度拆出复合报文，检查版本与截断情况
def rtcp_parts(data):
    pos=0
    while pos<len(data):
        if pos+4>len(data) or data[pos]>>6!=2:raise ValueError("Invalid RTCP header")
        end=pos+4+struct.unpack_from("!H",data,pos+2)[0]*4
        if end>len(data):raise ValueError("Truncated RTCP")
        yield data[pos:end]
        pos=end


# 把有界序号窗口中的到达时间编码为 TWCC 状态块及 250 微秒差值
def feedback_pack(arrivals, base, end, sender, count):
    total=(end-base)&65535
    if not 0<total<=512:raise ValueError("Invalid TWCC report window")
    first=next((arrivals[(base+i)&65535] for i in range(total) if (base+i)&65535 in arrivals),None)
    if first is None:return b""
    reference=int(first//0.064)
    previous=reference*0.064
    statuses,deltas=[],bytearray()
    for i in range(total):
        received=arrivals.get((base+i)&65535)
        if received is None:
            statuses.append(0)
            continue
        delta=round((received-previous)/0.00025)
        previous+=delta*0.00025
        if not -32768<=delta<=32767:raise ValueError("TWCC delta out of range")
        statuses.append(1 if 0<=delta<=255 else 2)
        deltas+=struct.pack("!B",delta) if statuses[-1]==1 else struct.pack("!h",delta)
    chunks=bytearray()
    for start in range(0,total,7):
        chunk=0xC000
        for i,status in enumerate(statuses[start:start+7]):chunk|=status<<(12-2*i)
        chunks+=struct.pack("!H",chunk)
    payload=struct.pack("!IIHH",sender,0,base,total)+(reference&0xffffff).to_bytes(3,"big")+bytes([count&255])+chunks+deltas
    payload+=b"\0"*(-len(payload)%4)
    return struct.pack("!BBH",0x8f,205,len(payload)//4)+payload


# 解析 TWCC 的运行长度或状态向量块，恢复每个序号的到达时间或丢失标记
def feedback_unpack(raw):
    if len(raw)<20 or raw[0]&31!=15 or raw[1]!=205:raise ValueError("Not TWCC")
    base,total=struct.unpack_from("!HH",raw,12)
    if total>4096:raise ValueError("TWCC window too large")
    reference=int.from_bytes(raw[16:19],"big")*0.064
    statuses,pos=[],20
    while len(statuses)<total:
        if pos+2>len(raw):raise ValueError("Truncated TWCC status")
        chunk=struct.unpack_from("!H",raw,pos)[0]
        pos+=2
        if not chunk&0x8000:
            symbol=(chunk>>13)&3
            run=chunk&8191
            if not run:raise ValueError("Empty TWCC run")
            statuses.extend([symbol]*min(run,total-len(statuses)))
        elif chunk&0x4000:
            statuses.extend((chunk>>(12-2*i))&3 for i in range(7))
        else:
            statuses.extend((chunk>>(13-i))&1 for i in range(14))
    result=[]
    stamp=reference
    for i,status in enumerate(statuses[:total]):
        if status==3:raise ValueError("Reserved TWCC status")
        if status:
            size=1 if status==1 else 2
            if pos+size>len(raw):raise ValueError("Truncated TWCC delta")
            delta=int.from_bytes(raw[pos:pos+size],"big",signed=status==2)
            pos+=size
            stamp+=delta*0.00025
            result.append(((base+i)&65535,stamp))
        else:result.append(((base+i)&65535,None))
    return result


# 维护单个 transport 的收发历史、反馈去重与目标码率
class TwccState:
    def __init__(self,emit):
        self.emit=emit
        self.sent=OrderedDict()
        self.arrivals={}
        self.next_seq=0
        self.base=None
        self.feedback_count=0
        self.last_report=time.monotonic()
        self.target=1000000
        self.last_loss=0.0
        self.last_adjust=0
        self.seen_feedback=OrderedDict()

    # 分配回绕的传输级序号，并记录发送时间和包长用于匹配反馈
    def sent_packet(self,size):
        seq=self.next_seq
        self.next_seq=(seq+1)&65535
        self.sent[seq]=(time.monotonic(),size)
        while len(self.sent)>4096:self.sent.popitem(last=False)
        return seq

    # 记录首次到达时间，过滤旧窗口并在跨度过大时重建反馈基线
    def received(self,seq):
        if self.base is None:self.base=seq
        delta=(seq-self.base)&65535
        if delta>=32768:return
        if delta>=512:
            self.base=seq
            self.arrivals.clear()
        self.arrivals.setdefault(seq,time.monotonic())

    # 保留末尾三个序号等待乱序，其余窗口生成反馈并推进报告起点
    def report(self,sender):
        if self.base is None or not self.arrivals:return b""
        furthest=max((s-self.base)&65535 for s in self.arrivals)
        # Hold the last 3 sequence numbers for modest network reordering
        total=furthest-2
        if total<=0:return b""
        end=(self.base+min(total,512))&65535
        packet=feedback_pack(self.arrivals,self.base,end,sender,self.feedback_count)
        self.feedback_count=(self.feedback_count+1)&255
        for i in range((end-self.base)&65535):self.arrivals.pop((self.base+i)&65535,None)
        self.base=end
        self.last_report=time.monotonic()
        return packet

    # 去重并匹配发送历史，计算丢包和时延趋势，限频调整视频编码器码率
    def consume(self,packet,senders):
        key=(packet[12:16],packet[19])
        if key in self.seen_feedback:return
        self.seen_feedback[key]=True
        while len(self.seen_feedback)>256:self.seen_feedback.popitem(last=False)
        reports=feedback_unpack(packet)
        known=[(seq,arrival,self.sent.get(seq)) for seq,arrival in reports if seq in self.sent]
        if not known:return
        lost=sum(arrival is None for _,arrival,_ in known)/len(known)
        self.last_loss=lost
        received=[(arrival,meta[0]) for _,arrival,meta in known if arrival is not None]
        trend=0
        if len(received)>=2:
            trend=(received[-1][0]-received[0][0])-(received[-1][1]-received[0][1])
        now=time.monotonic()
        if now-self.last_adjust<0.2:return
        self.last_adjust=now
        self.target=int(max(64000,min(3000000,self.target*(0.85 if lost>0.1 or trend>0.015 else 1.03))))
        effective=[]
        for sender in senders:
            encoder=sender._RTCRtpSender__encoder
            if encoder is not None and hasattr(encoder,"target_bitrate"):
                encoder.target_bitrate=self.target
                effective.append(encoder.target_bitrate)
        self.emit("twcc.feedback.received",packets=len(known),loss=round(lost,4),
                  delay_trend_ms=round(trend*1000,3),target_bitrate=self.target,effective_bitrates=effective)
