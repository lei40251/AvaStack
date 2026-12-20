# PCMA 波形丢包隐藏：使用近期音频衰减重复填补短缺口
# 这是 PLC 而非冗余纠错；输出采用 8 kHz 单声道 PCM，并维护连续的本地播放时间戳
"""PCMA 的波形 PLC（丢包隐藏）；不是 FEC，也不是 ITU-T Appendix I 的完整实现

功能：PCMA 的波形 PLC（丢包隐藏），不是 FEC。
上游：rtc/opus_receive.py。
下游：第三方 aiortc（G.711 解码器）。
"""
from array import array  # 标准库 array：紧凑数值数组
from fractions import Fraction  # 标准库 fractions：精确分数换算

import av  # 第三方 PyAV：FFmpeg 音视频编解码
from aiortc.codecs.g711 import PcmaDecoder  # 第三方 aiortc：WebRTC 协议实现


# 持有 PCMA 解码器与近期 PCM 历史，提供短缺口的衰减波形填补
class PcmaPlcDecoder:
    # PCMA 是 G.711 A-law 8kHz 单声道编码；PLC 用历史波形掩盖丢包听感，不是真正恢复原包
    def __init__(self, emit, stats):
        # emit 与 stats 分别为诊断回调和统计字典，setdefault 保留其他模块已计数的值
        self.decoder, self.emit, self.stats = PcmaDecoder(), emit, stats
        for key in ("fec_frames", "plc_frames", "plc_samples", "decoded_packets", "resets", "errors"):
            stats.setdefault(key, 0)
        # previous 保存上一编码包序号/时间戳/长度；history 保存近期 PCM，next_pts 为连续输出时钟
        self.previous, self.history, self.next_pts = None, [], 0

    # 将有符号 16 位样本封装为 8 kHz 单声道帧，并推进连续播放时间戳
    # 将样本列表打包为 s16 音频帧，时间基1/8000代表每个 PTS 单位为一个音频样本
    def frame(self, values):
        frame = av.AudioFrame(format="s16", layout="mono", samples=len(values))
        frame.sample_rate, frame.pts, frame.time_base = 8000, self.next_pts, Fraction(1, 8000)
        frame.planes[0].update(array("h", values).tobytes())
        self.next_pts += len(values)
        return frame

    # 用序号和 RTP 时间戳识别短缺口，以历史波形衰减填补并保持输出 PTS 连续
    # 使用 aiortc PcmaDecoder 解码当前包，转成有符号16位样本数组后进行缺口补偿
    def decode(self, encoded):
        current = self.decoder.decode(encoded)[0]
        pcm = array("h")
        pcm.frombytes(bytes(current.planes[0])[:current.samples*2])
        output, gap = [], 0
        # 严重连续性问题触发重置时丢弃旧历史，下一包作为重新同步基线
        if encoded.reset_decoder:
            self.previous, self.history = None, []
        if self.previous is None:
            self.next_pts = max(self.next_pts, encoded.timestamp)
        else:
            # RTP 序号16位和时间戳32位会回绕，位掩码实现无符号环形差值
            seq, timestamp, duration = self.previous
            step = (encoded.sequence_number-seq) & 65535
            elapsed = (encoded.rtp_timestamp-timestamp) & 0xFFFFFFFF
            # 序号重复或向后半个序号空间表示旧包，避免重复输出
            if not step or step >= 32768:
                return []
            # 时间戳间隔减上一包样本数即缺失样本量；960样本等于120ms，超长缺口重新同步
            gap = elapsed-duration
            if elapsed >= 0x80000000 or gap < 0 or (step > 1 and gap > 960):
                self.stats["resets"] += 1
                self.emit("audio.pcma.reset", reason="long_gap_or_discontinuity")
                self.history, gap = [], 0
            # 连续序号仍可能有时间戳跳跃（例如静音抑制），只推进时间戳而不当作丢包
            elif step == 1:
                self.next_pts += gap
                gap = 0
        if gap:
            # 缺口较短时在近期历史中搜索重复波形周期，选择差平方误差最小的候选周期
            history = self.history
            lag = min(80, len(history)) or 1
            if len(history) >= 240:
                # error 计算候选周期与最新80个样本的平方差之和，数值越小代表波形越相似
                def error(period):
                    return sum((history[-80+i]-history[-80-period+i])**2 for i in range(80))
                lag = min(range(20, min(160,len(history)-80)+1), key=error)
            # 重复找到的周期并逐渐衰减音量，避免缺口越长回放的旧声音越突兀
            cycle = history[-lag:] if history else [0]
            concealed = [int(cycle[i % len(cycle)]*max(0,1-i/480)) for i in range(gap)]
            # 按每20ms的160个8kHz样本生成补偿音频帧，使输出时间轴保持连续
            for offset in range(0,gap,160):
                output.append(self.frame(concealed[offset:offset+160]))
            # 新包开始最多40样本做交叉淡入，降低补偿波形与真实声音交界处的跳变
            fade = min(40,len(pcm))
            for i in range(fade):
                continuation = int(cycle[(gap+i)%len(cycle)]*max(0,1-(gap+i)/480))
                pcm[i] = int((continuation*(fade-i)+pcm[i]*i)/fade)
            self.stats["plc_frames"] += (gap+159)//160
            self.stats["plc_samples"] += gap
            self.emit("audio.pcma.plc", lost_packets=step-1, plc_samples=gap)
        # 输出解码得到的原始帧，更新最近40ms历史和上一包基线
        output.append(self.frame(pcm))
        self.history = (self.history+list(pcm))[-320:]
        self.previous = (encoded.sequence_number,encoded.rtp_timestamp,len(pcm))
        self.stats["decoded_packets"] += 1
        return output
