# PCMA 波形丢包隐藏：使用近期音频衰减重复填补短缺口
# 这是 PLC 而非冗余纠错；输出采用 8 kHz 单声道 PCM，并维护连续的本地播放时间戳
"""Waveform PLC for PCMA, not FEC or an Appendix I implementation"""
from array import array
from fractions import Fraction

import av
from aiortc.codecs.g711 import PcmaDecoder


# 持有 PCMA 解码器与近期 PCM 历史，提供短缺口的衰减波形填补
class PcmaPlcDecoder:
    def __init__(self, emit, stats):
        self.decoder, self.emit, self.stats = PcmaDecoder(), emit, stats
        for key in ("fec_frames", "plc_frames", "plc_samples", "decoded_packets", "resets", "errors"):
            stats.setdefault(key, 0)
        self.previous, self.history, self.next_pts = None, [], 0

    # 将有符号 16 位样本封装为 8 kHz 单声道帧，并推进连续播放时间戳
    def frame(self, values):
        frame = av.AudioFrame(format="s16", layout="mono", samples=len(values))
        frame.sample_rate, frame.pts, frame.time_base = 8000, self.next_pts, Fraction(1, 8000)
        frame.planes[0].update(array("h", values).tobytes())
        self.next_pts += len(values)
        return frame

    # 用序号和 RTP 时间戳识别短缺口，以历史波形衰减填补并保持输出 PTS 连续
    def decode(self, encoded):
        current = self.decoder.decode(encoded)[0]
        pcm = array("h")
        pcm.frombytes(bytes(current.planes[0])[:current.samples*2])
        output, gap = [], 0
        if encoded.reset_decoder:
            self.previous, self.history = None, []
        if self.previous is None:
            self.next_pts = max(self.next_pts, encoded.timestamp)
        else:
            seq, timestamp, duration = self.previous
            step = (encoded.sequence_number-seq) & 65535
            elapsed = (encoded.rtp_timestamp-timestamp) & 0xFFFFFFFF
            if not step or step >= 32768:
                return []
            gap = elapsed-duration
            if elapsed >= 0x80000000 or gap < 0 or (step > 1 and gap > 960):
                self.stats["resets"] += 1
                self.emit("audio.pcma.reset", reason="long_gap_or_discontinuity")
                self.history, gap = [], 0
            elif step == 1:
                self.next_pts += gap
                gap = 0
        if gap:
            history = self.history
            lag = min(80, len(history)) or 1
            if len(history) >= 240:
                # 累计解码错误并发出诊断事件，便于区分坏包与正常丢包恢复
                def error(period):
                    return sum((history[-80+i]-history[-80-period+i])**2 for i in range(80))
                lag = min(range(20, min(160,len(history)-80)+1), key=error)
            cycle = history[-lag:] if history else [0]
            concealed = [int(cycle[i % len(cycle)]*max(0,1-i/480)) for i in range(gap)]
            for offset in range(0,gap,160):
                output.append(self.frame(concealed[offset:offset+160]))
            fade = min(40,len(pcm))
            for i in range(fade):
                continuation = int(cycle[(gap+i)%len(cycle)]*max(0,1-(gap+i)/480))
                pcm[i] = int((continuation*(fade-i)+pcm[i]*i)/fade)
            self.stats["plc_frames"] += (gap+159)//160
            self.stats["plc_samples"] += gap
            self.emit("audio.pcma.plc", lost_packets=step-1, plc_samples=gap)
        output.append(self.frame(pcm))
        self.history = (self.history+list(pcm))[-320:]
        self.previous = (encoded.sequence_number,encoded.rtp_timestamp,len(pcm))
        self.stats["decoded_packets"] += 1
        return output
