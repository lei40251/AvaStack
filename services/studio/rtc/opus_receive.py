# Opus 有界乱序缓冲、原生 libopus FEC/PLC 解码及接收器生命周期适配
# 序号按 16 位、时间戳按 32 位处理回绕；恢复工作有上限，源切换或时间戳异常时重置状态
"""Bounded Opus receive reordering and native FEC decoding for aiortc 1.15.0"""

import asyncio
import copy
import ctypes
import ctypes.util
import fractions
import logging
import threading
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path

import av
from aiortc.codecs import get_decoder
from aiortc.jitterbuffer import JitterBuffer, JitterFrame

from .pcma_receive import PcmaPlcDecoder

LOG = logging.getLogger(__name__)
RATE = 48000
# 48 kHz 下 5760 样本对应 120 ms，用于约束可恢复间隙和单包时长
MAX_GAP = 5760
TIME_BASE = fractions.Fraction(1, RATE)


# 优先加载 PyAV 随附的 libopus，绑定 FEC 检测和解码的原生函数签名
@lru_cache(maxsize=1)
def opus_library():
    # Prefer the exact library shipped with PyAV, which the encoder already uses
    candidates = list(Path(av.__file__).parent.parent.glob("av.libs/*opus*"))
    system = ctypes.util.find_library("opus")
    if system:
        candidates.append(system)
    for candidate in candidates:
        try:
            library = ctypes.CDLL(str(candidate))
            library.opus_packet_has_lbrr.argtypes = [ctypes.c_char_p, ctypes.c_int]
            library.opus_packet_get_nb_samples.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
            library.opus_decoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
            library.opus_decoder_create.restype = ctypes.c_void_p
            library.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
            library.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
            return library
        except (OSError, AttributeError):
            continue
    raise RuntimeError("Opus receive FEC requires libopus with opus_packet_has_lbrr")


# 以有界窗口整理音频包，给恢复解码器保留线路序号与时间戳
class OpusReorderBuffer:
    def __init__(self, opus_pts, capacity=32, prefetch=4):
        self.opus_pts = opus_pts
        self.capacity = capacity
        self.prefetch = prefetch
        self.fallback = JitterBuffer(capacity=16, prefetch=4)
        self.pending = {}
        self.skipped = set()
        self.expected = None
        self.ssrc = None
        self.started = False
        self.reset = True
        self.retired = []
        self.was_opus = False
        self.payload_type = None

    # 按 SSRC、负载类型和序号窗口处理重置、重复与迟到包，再取可播放帧
    def add(self, packet):
        if packet.payload_type not in self.opus_pts:
            if self.was_opus:
                self.pending.clear()
                self.expected = None
                self.fallback = JitterBuffer(capacity=16, prefetch=4)
            self.was_opus = False
            return self.fallback.add(packet)
        if not self.was_opus:
            self.expected = None
        self.was_opus = True
        if packet.ssrc in self.retired:
            return False, None
        if self.expected is None or packet.ssrc != self.ssrc or packet.payload_type != self.payload_type:
            if self.ssrc is not None and packet.ssrc != self.ssrc:
                self.retired = (self.retired + [self.ssrc])[-8:]
            self._reset(packet)
        delta = (packet.sequence_number - self.expected) & 65535
        if delta >= 32768:
            if ((self.expected - packet.sequence_number) & 65535) < 100:
                return False, None
            self._reset(packet)
        elif delta >= self.capacity:
            self._reset(packet)
        if packet.sequence_number in self.pending:
            return False, None
        self.pending[packet.sequence_number] = packet
        return False, self._pop()

    # 记录明确属于填充包的序号，避免把它作为丢失的音频继续等待
    def skip_sequence(self, ssrc, sequence):
        if self.expected is None or self.ssrc != ssrc:
            return None
        if ((sequence-self.expected)&65535)>=32768:
            return None
        self.skipped.add(sequence)
        if len(self.skipped)>128:
            self.skipped.clear()
        return self._pop()

    # 以新包建立缓冲基线，清空旧包并标记下一帧需要重置解码器
    def _reset(self, packet):
        self.pending.clear()
        self.skipped.clear()
        self.expected = packet.sequence_number
        self.ssrc = packet.ssrc
        self.payload_type = packet.payload_type
        self.started = False
        self.reset = True

    # 等待有限预取与乱序窗口，按回绕后的距离选择下一个包并附加恢复元数据
    def _pop(self, flush=False):
        while self.expected in self.skipped:
            self.skipped.remove(self.expected)
            self.expected=(self.expected+1)&65535
        if not self.pending:
            return None
        if not self.started:
            if not flush and len(self.pending) < self.prefetch:
                return None
            self.started = True
        nearest = min(self.pending, key=lambda seq: (seq - self.expected) & 65535)
        if nearest != self.expected and not flush:
            furthest = max((seq - self.expected) & 65535 for seq in self.pending)
            if furthest < self.prefetch - 1:
                return None
        packet = self.pending.pop(nearest)
        self.expected = (nearest + 1) & 65535
        frame = JitterFrame(data=packet._data, timestamp=packet.timestamp)
        frame.sequence_number = packet.sequence_number
        frame.rtp_timestamp = packet.timestamp
        frame.ssrc = packet.ssrc
        frame.payload_type = packet.payload_type
        frame.reset_decoder = self.reset
        self.reset = False
        return frame

    # 停止时刷新缓冲尾部，不再等待预取条件
    def drain(self):
        while self.pending:
            yield self._pop(flush=True)


# 持有原生 Opus 状态，按缺口选择带内 FEC、PLC 或状态重置
class OpusFecDecoder:
    def __init__(self, emit=None, stats=None):
        self.library = opus_library()
        self.emit = emit or (lambda *args, **kwargs: None)
        self.stats = stats if stats is not None else {}
        for key in ("fec_frames", "plc_frames", "plc_samples", "decoded_packets", "resets", "errors"):
            self.stats.setdefault(key, 0)
        self.state = None
        self.previous = None
        self.next_pts = 0

    # 销毁旧原生状态并创建 48 kHz 双声道 Opus 解码器
    def _restart(self):
        self.close()
        error = ctypes.c_int()
        self.state = self.library.opus_decoder_create(RATE, 2, ctypes.byref(error))
        if not self.state or error.value:
            raise ValueError("opus_decoder_create failed: " + str(error.value))
        self.previous = None

    # 释放 libopus 原生解码状态，清空指针以便安全重复关闭
    def close(self):
        if self.state:
            self.library.opus_decoder_destroy(self.state)
            self.state = None

    # 调用 libopus 普通解码、带内 FEC 或空输入 PLC，输出递增 PTS 的音频帧
    def _decode(self, data, samples, fec=False):
        output = (ctypes.c_int16 * (samples * 2))()
        count = self.library.opus_decode(self.state, data, len(data) if data else 0,
                                         output, samples, int(fec))
        if count != samples:
            raise ValueError("Unexpected Opus decode result: " + str(count))
        frame = av.AudioFrame(format="s16", layout="stereo", samples=count)
        frame.sample_rate = RATE
        frame.pts = self.next_pts
        frame.time_base = TIME_BASE
        frame.planes[0].update(bytes(output))
        self.next_pts += count
        return frame

    # 核对包时长与缺口，对最近丢帧优先使用 LBRR，其余缺口使用有界 PLC
    def decode(self, encoded):
        data = encoded.data
        samples = self.library.opus_packet_get_nb_samples(data, len(data), RATE)
        if samples <= 0 or samples > MAX_GAP:
            raise ValueError("Invalid Opus packet duration")
        if not self.state:
            self.next_pts = max(self.next_pts, encoded.timestamp)
            self._restart()
        elif encoded.reset_decoder:
            self.stats["resets"] += 1
            self.emit("audio.fec.reset", reason="source_or_buffer_reset")
            self._restart()
        frames = []
        if self.previous is not None:
            seq, timestamp, duration = self.previous
            step = (encoded.sequence_number - seq) & 65535
            elapsed = (encoded.rtp_timestamp - timestamp) & 0xFFFFFFFF
            if not step or step >= 32768:
                return []
            missing = step - 1
            gap = elapsed - duration
            # Extra sequence numbers can be RTP padding, not missing audio frames
            if missing and gap>=0 and duration==samples and gap%duration==0:
                missing=min(missing,gap//duration)
            if elapsed >= 0x80000000 or gap < 0 or (missing and
                    (gap > MAX_GAP or gap <= 0 or gap % 120)):
                self.stats["resets"] += 1
                self.emit("audio.fec.reset", reason="timestamp_discontinuity_or_long_gap",
                          missing_packets=missing)
                # Bound work and retain a plausible time gap, without manufacturing long audio
                if 0 <= gap <= RATE * 5:
                    self.next_pts += gap
                self._restart()
            elif missing:
                inferred = gap // missing if gap % missing == 0 else 0
                attempt_fec = inferred == duration == samples
                recover = attempt_fec and self.library.opus_packet_has_lbrr(data, len(data)) == 1
                plc_samples = gap - (inferred if recover else 0)
                remaining = gap - (inferred if attempt_fec else 0)
                while remaining:
                    count = min(remaining, 960)
                    frames.append(self._decode(None, count))
                    self.stats["plc_frames"] += 1
                    self.stats["plc_samples"] += count
                    remaining -= count
                if attempt_fec:
                    # Let libopus perform its defined PLC fallback when LBRR is absent
                    frames.append(self._decode(data, inferred, fec=True))
                    if recover:
                        self.stats["fec_frames"] += 1
                    else:
                        self.stats["plc_frames"] += 1
                        self.stats["plc_samples"] += inferred
                self.emit("audio.fec.recovery", lost_packets=missing, fec_frames=int(recover),
                          plc_samples=plc_samples, next_sequence=encoded.sequence_number)
            elif gap:
                # Contiguous sequence with a timestamp gap is DTX, not packet loss
                self.next_pts += gap
        frames.append(self._decode(data, samples))
        self.stats["decoded_packets"] += 1
        self.previous = (encoded.sequence_number, encoded.rtp_timestamp, samples)
        return frames


# 在独立线程消费编码帧，按格式选择解码器并把输出安全投递回事件循环
def decoder_worker(loop, input_q, output_q, emit, stats, opus_fec=True):
    decoder = None
    codec_name = None
    try:
        while True:
            item = input_q.get()
            if item is None:
                break
            codec, encoded = item
            if codec.mimeType != codec_name:
                if isinstance(decoder, OpusFecDecoder):
                    decoder.close()
                if codec.mimeType.lower() == "audio/opus" and opus_fec and hasattr(encoded, "rtp_timestamp"):
                    decoder = OpusFecDecoder(emit, stats)
                elif codec.mimeType.lower() == "audio/pcma" and hasattr(encoded, "rtp_timestamp"):
                    decoder = PcmaPlcDecoder(emit, stats)
                else:
                    decoder = get_decoder(codec)
                codec_name = codec.mimeType
            try:
                frames = decoder.decode(encoded)
            except (ValueError, av.FFmpegError) as error:
                stats["errors"] = stats.get("errors", 0) + 1
                emit("audio.decoder.error", error=str(error))
                if isinstance(decoder, OpusFecDecoder):
                    decoder.close()
                    decoder.previous = None
                continue
            for frame in frames:
                asyncio.run_coroutine_threadsafe(output_q.put(frame), loop)
    finally:
        if isinstance(decoder, OpusFecDecoder):
            decoder.close()
        emit("audio.decoder.summary", **stats)
        asyncio.run_coroutine_threadsafe(output_q.put(None), loop)


# 按开关和协商编码安装接收恢复，复制编码参数以免影响其他连接
def configure_audio_receivers(pc, settings, diagnostics=None, *, reorder_opus=False, low_latency=False):
    pcma_plc = getattr(settings, "pcma_plc", True)
    if not settings.opus_fec and not pcma_plc and not reorder_opus:
        return
    if version("aiortc") != "1.15.0":
        raise RuntimeError("Opus receive policy requires aiortc==1.15.0")
    for transceiver in pc.getTransceivers():
        if transceiver.kind != "audio" or not any(
                ((settings.opus_fec or reorder_opus) and c.mimeType.lower() == "audio/opus") or
                (pcma_plc and c.mimeType.lower() == "audio/pcma") for c in transceiver._codecs):
            continue
        # Verify native support before advertising receive capability in the Answer
        if settings.opus_fec and any(c.mimeType.lower() == "audio/opus" for c in transceiver._codecs):
            opus_library()
        transceiver._codecs = copy.deepcopy(transceiver._codecs)
        for codec in transceiver._codecs:
            if settings.opus_fec and codec.mimeType.lower() == "audio/opus":
                codec.parameters["useinbandfec"] = 1
        _configure_receiver(transceiver.receiver, diagnostics, settings.opus_fec, pcma_plc,
                            reorder_opus=reorder_opus, opus_prefetch=1 if low_latency and not settings.opus_fec else 4)


# 为当前接收器替换缓冲和解码线程，保留原有注册与停止路径
def _configure_receiver(receiver, diagnostics, opus_fec=True, pcma_plc=True, *, reorder_opus=False, opus_prefetch=4):
    original_receive = receiver.receive
    original_stop = receiver._RTCRtpReceiver__stop_decoder
    emit = diagnostics.event if diagnostics else (lambda *args, **kwargs: None)

    # 持续读取浏览器音频帧，重采样后交给输入处理流程
    async def receive(parameters):
        opus_pts = {c.payloadType for c in parameters.codecs
                    if (opus_fec or reorder_opus) and c.mimeType.lower() == "audio/opus"}
        recovery_pts = opus_pts | {c.payloadType for c in parameters.codecs if pcma_plc and c.mimeType.lower() == "audio/pcma"}
        if not recovery_pts:
            return await original_receive(parameters)
        if receiver._RTCRtpReceiver__started:
            return
        # This is the pinned receive() setup, with an instance-local buffer and worker
        for codec in parameters.codecs:
            receiver._RTCRtpReceiver__codecs[codec.payloadType] = codec
        buffer = OpusReorderBuffer(recovery_pts, prefetch=opus_prefetch)
        stats = {}
        receiver._audio_recovery_buffer = buffer
        receiver._audio_recovery_stats = stats
        if opus_pts and opus_fec:
            receiver._opus_fec_buffer = buffer
            receiver._opus_fec_stats = stats
        receiver._RTCRtpReceiver__jitter_buffer = buffer
        receiver._RTCRtpReceiver__decoder_thread = threading.Thread(
            target=decoder_worker, name="opus-fec-decoder",
            args=(asyncio.get_running_loop(), receiver._RTCRtpReceiver__decoder_queue,
                  receiver.track._queue, emit, stats, opus_fec))
        receiver._RTCRtpReceiver__decoder_thread.start()
        receiver.transport._register_rtp_receiver(receiver, parameters)
        receiver._RTCRtpReceiver__rtcp_task = asyncio.ensure_future(receiver._run_rtcp())
        receiver._RTCRtpReceiver__started = True
        # 直驱可只启用乱序缓冲，不能把已登记的 Opus PT 当作 FEC 已启用。
        fec_available = opus_fec and bool(opus_pts)
        emit("audio.decoder.configured", codec=parameters.codecs[0].mimeType,
             fec=fec_available and parameters.codecs[0].mimeType.lower() == "audio/opus",
             opus_fec_available=fec_available, pcma_plc=pcma_plc,
             reorder_packets=buffer.prefetch - 1, capacity=buffer.capacity)

    # 先把有界缓冲尾部送入解码队列，再调用原有停止标记与线程回收逻辑
    def stop_decoder():
        if receiver._RTCRtpReceiver__decoder_thread and hasattr(receiver, "_audio_recovery_buffer"):
            # Release the bounded tail before the existing stop sentinel and thread join
            for frame in receiver._audio_recovery_buffer.drain():
                frame.timestamp = receiver._RTCRtpReceiver__timestamp_mapper.map(frame.timestamp)
                codec = receiver._RTCRtpReceiver__codecs[frame.payload_type]
                receiver._RTCRtpReceiver__decoder_queue.put((codec, frame))
        original_stop()

    receiver.receive = receive
    receiver._RTCRtpReceiver__stop_decoder = stop_decoder
