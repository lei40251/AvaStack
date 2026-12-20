# Opus 有界乱序缓冲、原生 libopus FEC/PLC 解码及接收器生命周期适配
# 序号按 16 位、时间戳按 32 位处理回绕；恢复工作有上限，源切换或时间戳异常时重置状态
"""面向 aiortc 1.15.0 的有界 Opus 接收乱序缓冲与原生 FEC 解码

功能：Opus 接收乱序缓冲与原生 FEC 解码（适配 aiortc 1.15.0）。
上游：api/webrtc.py、rtc/extended_media.py、rtc/uplink_loss.py、sip/media.py。
下游：rtc/pcma_receive.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import copy  # 标准库 copy：深浅拷贝
import ctypes  # 标准库 ctypes：调用 C 原生库
import ctypes.util  # 标准库 ctypes：调用 C 原生库
import fractions  # 标准库 fractions：精确分数换算
import logging  # 标准库 logging：日志记录
import threading  # 标准库 threading：线程
from functools import lru_cache  # 标准库 functools：函数工具
from importlib.metadata import version  # 标准库 importlib.metadata：查询已装包版本
from pathlib import Path  # 标准库 pathlib：文件路径

import av  # 第三方 PyAV：FFmpeg 音视频编解码
from aiortc.codecs import get_decoder  # 第三方 aiortc：WebRTC 协议实现
from aiortc.jitterbuffer import JitterBuffer, JitterFrame  # 第三方 aiortc：WebRTC 协议实现

from .pcma_receive import PcmaPlcDecoder  # 项目内：PCMA 丢包隐藏解码器

LOG = logging.getLogger(__name__)
# RTP Opus 规范使用固定48kHz时间戳时钟；TIME_BASE 表示单个采样周期
RATE = 48000
# 48 kHz 下 5760 样本对应 120 ms，用于约束可恢复间隙和单包时长
MAX_GAP = 5760
TIME_BASE = fractions.Fraction(1, RATE)


# 优先加载 PyAV 随附的 libopus，绑定 FEC 检测和解码的原生函数签名
@lru_cache(maxsize=1)
# lru_cache 只加载一次原生动态库；ctypes 用 Python 调用 C 函数，直接使用 libopus 的 FEC 与 PLC 能力
def opus_library():
    # 优先使用 PyAV 自带的 libopus，以便和现有编解码器保持兼容；找不到再尝试系统库
    candidates = list(Path(av.__file__).parent.parent.glob("av.libs/*opus*"))
    system = ctypes.util.find_library("opus")
    if system:
        candidates.append(system)
    for candidate in candidates:
        try:
            # CDLL 加载动态库；argtypes 声明 C 函数参数类型，restype 声明返回类型，防止指针被误解释
            library = ctypes.CDLL(str(candidate))
            # opus_packet_has_lbrr 判断当前 Opus 包是否含前一帧的带内恢复数据，get_nb_samples 读取包时长
            library.opus_packet_has_lbrr.argtypes = [ctypes.c_char_p, ctypes.c_int]
            library.opus_packet_get_nb_samples.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
            # decoder_create 返回原生解码器地址，decode 写入有符号16位 PCM 缓冲，destroy 释放该地址
            library.opus_decoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
            library.opus_decoder_create.restype = ctypes.c_void_p
            library.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
            library.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
            return library
        # 库打不开或缺少所需函数时继续尝试下一个候选，全部失败则在配置阶段报错
        except (OSError, AttributeError):
            continue
    # 说明：Opus 接收端 FEC 需要带 opus_packet_has_lbrr 的 libopus
    raise RuntimeError("Opus receive FEC requires libopus with opus_packet_has_lbrr")


# 以有界窗口整理音频包，给恢复解码器保留线路序号与时间戳
class OpusReorderBuffer:
    # 固定最大32包乱序窗口，默认预取4包；fallback 保留不使用定制恢复格式的原生抖动缓冲
    def __init__(self, opus_pts, capacity=32, prefetch=4):
        self.opus_pts = opus_pts
        self.capacity = capacity
        self.prefetch = prefetch
        self.fallback = JitterBuffer(capacity=16, prefetch=4)
        # pending 按RTP序号缓存尚未交给解码器的包，skipped 保存已知纯填充的序号
        self.pending = {}
        self.skipped = set()
        # expected 是下一包预期序号；ssrc 与 payload_type 标识当前解码源；reset 指下一帧应重启解码状态
        self.expected = None
        self.ssrc = None
        self.started = False
        self.reset = True
        self.retired = []
        self.was_opus = False
        self.payload_type = None

    # 按 SSRC、负载类型和序号窗口处理重置、重复与迟到包，再取可播放帧
    def add(self, packet):
        # 非恢复格式的包交给原生 JitterBuffer，格式切换时清空旧乱序队列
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
        # 已退休的旧 SSRC 可能仍有延迟到达的数据，直接忽略以防反复切回旧源
        if packet.ssrc in self.retired:
            return False, None
        # 首包、SSRC 或编码 PT 切换时建立新的缓存基线，最近最多保留8个旧源
        if self.expected is None or packet.ssrc != self.ssrc or packet.payload_type != self.payload_type:
            if self.ssrc is not None and packet.ssrc != self.ssrc:
                self.retired = (self.retired + [self.ssrc])[-8:]
            self._reset(packet)
        # RTP 序号16位，&65535 把差值截成模65536的环形距离，可正确处理65535到0的回绕
        delta = (packet.sequence_number - self.expected) & 65535
        # 距离大于等于半个序号空间通常意味着从后面到达的旧包；太远则重新建立基线
        if delta >= 32768:
            if ((self.expected - packet.sequence_number) & 65535) < 100:
                return False, None
            self._reset(packet)
        # 前方距离超出容量时不无限等待缺失包，按新序号重置
        elif delta >= self.capacity:
            self._reset(packet)
        # 同一序号已在缓存中说明是重复媒体包，原始内容只交付一次
        if packet.sequence_number in self.pending:
            return False, None
        self.pending[packet.sequence_number] = packet
        return False, self._pop()

    # 记录明确属于填充包的序号，避免把它作为丢失的音频继续等待
    # 已明确识别为 padding 的序号加入 skipped 集合，在计算音频缺口时越过它
    def skip_sequence(self, ssrc, sequence):
        if self.expected is None or self.ssrc != ssrc:
            return None
        # 晚于消费位置的旧填充包无需再次处理
        if ((sequence-self.expected)&65535)>=32768:
            return None
        self.skipped.add(sequence)
        if len(self.skipped)>128:
            self.skipped.clear()
        return self._pop()

    # 以新包建立缓冲基线，清空旧包并标记下一帧需要重置解码器
    # 清空缓存和填充状态，以新包作为期望序号和媒体源；下次输出帧附带 reset 标记
    def _reset(self, packet):
        self.pending.clear()
        self.skipped.clear()
        self.expected = packet.sequence_number
        self.ssrc = packet.ssrc
        self.payload_type = packet.payload_type
        self.started = False
        self.reset = True

    # 等待有限预取与乱序窗口，按回绕后的距离选择下一个包并附加恢复元数据
    # 取一个最接近播放位置的包；有已知填充序号时先递增 expected
    def _pop(self, flush=False):
        while self.expected in self.skipped:
            self.skipped.remove(self.expected)
            self.expected=(self.expected+1)&65535
        if not self.pending:
            return None
        # 首次播放先收到若干包作为预取，flush=True 关闭时不需要再等待
        if not self.started:
            if not flush and len(self.pending) < self.prefetch:
                return None
            self.started = True
        # min 的 key 函数比较环形距离，不直接按整数大小排序，因为序号可能发生回绕
        nearest = min(self.pending, key=lambda seq: (seq - self.expected) & 65535)
        # 若最早可用序号大于预期，继续等到后续窗口累积足够距离才决定缺包并播放
        if nearest != self.expected and not flush:
            furthest = max((seq - self.expected) & 65535 for seq in self.pending)
            if furthest < self.prefetch - 1:
                return None
        # 从 pending 删除被选中的包，更新 expected 到它的下一个序号
        packet = self.pending.pop(nearest)
        self.expected = (nearest + 1) & 65535
        # aiortc 的 JitterFrame 只含编解码数据和时间戳，额外附加线路序号与原始RTP时间戳供 FEC 判断
        frame = JitterFrame(data=packet._data, timestamp=packet.timestamp)
        frame.sequence_number = packet.sequence_number
        frame.rtp_timestamp = packet.timestamp
        frame.ssrc = packet.ssrc
        frame.payload_type = packet.payload_type
        frame.reset_decoder = self.reset
        self.reset = False
        return frame

    # 关闭媒体前尽量消费剩余已到达的包，避免丢弃音频尾部
    # 停止时刷新缓冲尾部，不再等待预取条件
    def drain(self):
        while self.pending:
            yield self._pop(flush=True)


# 持有原生 Opus 状态，按缺口选择带内 FEC、PLC 或状态重置
# 原生 Opus 解码器实例负责同一音频源的解码上下文、历史包信息以及连续 PTS
class OpusFecDecoder:
    def __init__(self, emit=None, stats=None):
        self.library = opus_library()
        # 无诊断回调时使用接收任意参数的空函数；统计字典可能由 audio receiver 提供
        self.emit = emit or (lambda *args, **kwargs: None)
        self.stats = stats if stats is not None else {}
        for key in ("fec_frames", "plc_frames", "plc_samples", "decoded_packets", "resets", "errors"):
            self.stats.setdefault(key, 0)
        # state 保存 C 解码器指针；previous 保存上一原始包的序号/时间戳/时长；next_pts 保存输出位置
        self.state = None
        self.previous = None
        self.next_pts = 0

    # 销毁旧原生状态并创建 48 kHz 双声道 Opus 解码器
    def _restart(self):
        self.close()
        # ctypes.byref 将可写的错误整数地址传给 C，创建48kHz双声道 decoder
        error = ctypes.c_int()
        self.state = self.library.opus_decoder_create(RATE, 2, ctypes.byref(error))
        if not self.state or error.value:
            # 说明：创建 Opus 解码器失败：
            raise ValueError("opus_decoder_create failed: " + str(error.value))
        self.previous = None

    # 释放 libopus 原生解码状态，清空指针以便安全重复关闭
    # 原生内存不由 Python 自动销毁，需要显式调用 destroy，并置空避免重复释放
    def close(self):
        if self.state:
            self.library.opus_decoder_destroy(self.state)
            self.state = None

    # 调用 libopus 普通解码、带内 FEC 或空输入 PLC，输出递增 PTS 的音频帧
    def _decode(self, data, samples, fec=False):
        # 输出缓冲为 int16 数组，samples 指每声道样本数，双声道所以长度乘2
        output = (ctypes.c_int16 * (samples * 2))()
        # 有 data 且 fec=True 时尝试恢复上一包；data=None 且长度0时调用丢包隐藏 PLC
        count = self.library.opus_decode(self.state, data, len(data) if data else 0,
                                         output, samples, int(fec))
        if count != samples:
            # 说明：Opus 解码返回了预期之外的结果：
            raise ValueError("Unexpected Opus decode result: " + str(count))
        # 将 C 输出封装为 PyAV 双声道 s16 音频；PTS 按实际解出的样本数平滑递增
        frame = av.AudioFrame(format="s16", layout="stereo", samples=count)
        frame.sample_rate = RATE
        frame.pts = self.next_pts
        frame.time_base = TIME_BASE
        frame.planes[0].update(bytes(output))
        self.next_pts += count
        return frame

    # 核对包时长与缺口，对最近丢帧优先使用 LBRR，其余缺口使用有界 PLC
    def decode(self, encoded):
        # 先通过 libopus 读取编码包声明的样本数，拒绝非法或超出120ms恢复限制的音频
        data = encoded.data
        samples = self.library.opus_packet_get_nb_samples(data, len(data), RATE)
        if samples <= 0 or samples > MAX_GAP:
            # 说明：Opus 包的时长不合法
            raise ValueError("Invalid Opus packet duration")
        # 首次解码建立时间轴；乱序缓冲通知 reset_decoder 时重建原生状态
        if not self.state:
            self.next_pts = max(self.next_pts, encoded.timestamp)
            self._restart()
        elif encoded.reset_decoder:
            self.stats["resets"] += 1
            self.emit("audio.fec.reset", reason="source_or_buffer_reset")
            self._restart()
        frames = []
        if self.previous is not None:
            # 根据上一包与当前包的16位序号、32位RTP时间戳求差；两个计数器都需要模运算
            seq, timestamp, duration = self.previous
            step = (encoded.sequence_number - seq) & 65535
            elapsed = (encoded.rtp_timestamp - timestamp) & 0xFFFFFFFF
            # 重复序号或迟到旧包不再解码输出
            if not step or step >= 32768:
                return []
            # 缺少的序号数量估算 missing；时间戳间隔减上一包时长得到真正音频缺失样本 gap
            missing = step - 1
            gap = elapsed - duration
            # 某些序号间隙属于填充包而非音频包，根据时间戳缺口缩小真实丢失数量
            if missing and gap>=0 and duration==samples and gap%duration==0:
                missing=min(missing,gap//duration)
            # 时间戳回退、超长缺口或不合法的 Opus 时长单位时重置解码器，限制恢复工作量
            if elapsed >= 0x80000000 or gap < 0 or (missing and
                    (gap > MAX_GAP or gap <= 0 or gap % 120)):
                self.stats["resets"] += 1
                self.emit("audio.fec.reset", reason="timestamp_discontinuity_or_long_gap",
                          missing_packets=missing)
                # 有限的正间隔只推进时间戳，不凭空合成长段音频再阻塞实时线程
                if 0 <= gap <= RATE * 5:
                    self.next_pts += gap
                self._restart()
            # 有丢包时只有前后包时长和推断的缺失包时长一致，才考虑从当前包恢复前一包
            elif missing:
                inferred = gap // missing if gap % missing == 0 else 0
                attempt_fec = inferred == duration == samples
                # LBRR 是 Opus 包中的前一帧冗余编码；恢复最多紧邻当前包的最后一个缺帧
                recover = attempt_fec and self.library.opus_packet_has_lbrr(data, len(data)) == 1
                plc_samples = gap - (inferred if recover else 0)
                # 更早的缺包先用 PLC 填补；按每960样本（20ms）一块恢复并推进输出时间
                remaining = gap - (inferred if attempt_fec else 0)
                while remaining:
                    count = min(remaining, 960)
                    frames.append(self._decode(None, count))
                    self.stats["plc_frames"] += 1
                    self.stats["plc_samples"] += count
                    remaining -= count
                # 向 libopus 传入当前压缩包及 fec=True，若它无LBRR则执行标准 PLC 退化路径
                if attempt_fec:
                    frames.append(self._decode(data, inferred, fec=True))
                    if recover:
                        self.stats["fec_frames"] += 1
                    else:
                        self.stats["plc_frames"] += 1
                        self.stats["plc_samples"] += inferred
                self.emit("audio.fec.recovery", lost_packets=missing, fec_frames=int(recover),
                          plc_samples=plc_samples, next_sequence=encoded.sequence_number)
            elif gap:
                # 序号连续但时间戳有缺口，这是 DTX（不连续发送），不是丢包
                self.next_pts += gap
        # 补完前面的缺口后，最后正常解码当前实际到达包；previous 仍以原始包建立新基线
        frames.append(self._decode(data, samples))
        self.stats["decoded_packets"] += 1
        self.previous = (encoded.sequence_number, encoded.rtp_timestamp, samples)
        return frames


# 在独立线程消费编码帧，按格式选择解码器并把输出安全投递回事件循环
# 解码工作放在线程里，从同步线程队列消费编码帧，防止原生 C 调用堵住 asyncio
def decoder_worker(loop, input_q, output_q, emit, stats, opus_fec=True):
    decoder = None
    codec_name = None
    try:
        while True:
            # None 是关闭解码器的线程队列哨兵；codec 包含当前 payload 的协商编码类型
            item = input_q.get()
            if item is None:
                break
            codec, encoded = item
            # 编码切换时释放旧 Opus 原生资源，根据格式及开关创建新解码器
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
            # 坏包只增加错误统计并跳过；Opus 原生解码器重置以便接收下一包
            try:
                frames = decoder.decode(encoded)
            except (ValueError, av.FFmpegError) as error:
                stats["errors"] = stats.get("errors", 0) + 1
                emit("audio.decoder.error", error=str(error))
                if isinstance(decoder, OpusFecDecoder):
                    decoder.close()
                    decoder.previous = None
                continue
            # 线程不可直接操作 asyncio.Queue，通过 run_coroutine_threadsafe 将输出调度回主事件循环
            for frame in frames:
                asyncio.run_coroutine_threadsafe(output_q.put(frame), loop)
    # 无论线程如何退出，都释放原生状态、汇总统计，并向上层音轨发送 None 通知结束
    finally:
        if isinstance(decoder, OpusFecDecoder):
            decoder.close()
        emit("audio.decoder.summary", **stats)
        asyncio.run_coroutine_threadsafe(output_q.put(None), loop)


# 按开关和协商编码安装接收恢复，复制编码参数以免影响其他连接
# 按协商结果与设置启用 Opus FEC/乱序或 PCMA PLC；全关闭时保留 aiortc 原生实现
def configure_audio_receivers(pc, settings, diagnostics=None, *, reorder_opus=False, low_latency=False):
    pcma_plc = getattr(settings, "pcma_plc", True)
    if not settings.opus_fec and not pcma_plc and not reorder_opus:
        return
    if version("aiortc") != "1.15.0":
        # 说明：Opus 接收策略要求 aiortc 版本为 1.15.0
        raise RuntimeError("Opus receive policy requires aiortc==1.15.0")
    for transceiver in pc.getTransceivers():
        if transceiver.kind != "audio" or not any(
                ((settings.opus_fec or reorder_opus) and c.mimeType.lower() == "audio/opus") or
                (pcma_plc and c.mimeType.lower() == "audio/pcma") for c in transceiver._codecs):
            continue
        # 在向对端声明 FEC 接收能力之前先检查本地原生库确实支持所需函数
        if settings.opus_fec and any(c.mimeType.lower() == "audio/opus" for c in transceiver._codecs):
            opus_library()
        # 深拷贝当前 transceiver 的编解码配置，避免修改其他连接共享能力表
        transceiver._codecs = copy.deepcopy(transceiver._codecs)
        for codec in transceiver._codecs:
            if settings.opus_fec and codec.mimeType.lower() == "audio/opus":
                codec.parameters["useinbandfec"] = 1
        # 低延迟且没有 FEC 时只预取1包，其余通常4包以保留恢复机会
        _configure_receiver(transceiver.receiver, diagnostics, settings.opus_fec, pcma_plc,
                            reorder_opus=reorder_opus, opus_prefetch=1 if low_latency and not settings.opus_fec else 4)


# 为当前接收器替换缓冲和解码线程，保留原有注册与停止路径
# 只替换当前 receiver 的接收启动和停止方法，其他连接不受影响
def _configure_receiver(receiver, diagnostics, opus_fec=True, pcma_plc=True, *, reorder_opus=False, opus_prefetch=4):
    original_receive = receiver.receive
    original_stop = receiver._RTCRtpReceiver__stop_decoder
    emit = diagnostics.event if diagnostics else (lambda *args, **kwargs: None)

    # 持续读取浏览器音频帧，重采样后交给输入处理流程
    # 此处建立编码包恢复路径：按协商 PT 选择定制抖动缓存与解码线程，启动后由原生 RTP 接收调用
    async def receive(parameters):
        opus_pts = {c.payloadType for c in parameters.codecs
                    if (opus_fec or reorder_opus) and c.mimeType.lower() == "audio/opus"}
        recovery_pts = opus_pts | {c.payloadType for c in parameters.codecs if pcma_plc and c.mimeType.lower() == "audio/pcma"}
        # 没有需要恢复的编码时保持原生 receive，不重复启动已运行的接收器
        if not recovery_pts:
            return await original_receive(parameters)
        if receiver._RTCRtpReceiver__started:
            return
        # 这就是固定版本的 receive() 初始化：实例本地缓冲加工作线程
        for codec in parameters.codecs:
            receiver._RTCRtpReceiver__codecs[codec.payloadType] = codec
        # 乱序缓冲收集 RTP 包，再通过 aiortc 编码队列交给解码线程
        buffer = OpusReorderBuffer(recovery_pts, prefetch=opus_prefetch)
        stats = {}
        receiver._audio_recovery_buffer = buffer
        receiver._audio_recovery_stats = stats
        if opus_pts and opus_fec:
            receiver._opus_fec_buffer = buffer
            receiver._opus_fec_stats = stats
        receiver._RTCRtpReceiver__jitter_buffer = buffer
        # 后台线程接收当前事件循环、编码队列和 RemoteStreamTrack 输出队列，负责解码与恢复
        receiver._RTCRtpReceiver__decoder_thread = threading.Thread(
            target=decoder_worker, name="opus-fec-decoder",
            args=(asyncio.get_running_loop(), receiver._RTCRtpReceiver__decoder_queue,
                  receiver.track._queue, emit, stats, opus_fec))
        receiver._RTCRtpReceiver__decoder_thread.start()
        # 注册 RTP 路由及 RTCP 处理任务，置位已启动状态，避免重复创建线程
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
    # 停止前先刷新等待中的有限音频尾部，再调用原有停止方法发送哨兵和 join 解码线程
    def stop_decoder():
        if receiver._RTCRtpReceiver__decoder_thread and hasattr(receiver, "_audio_recovery_buffer"):
            for frame in receiver._audio_recovery_buffer.drain():
                frame.timestamp = receiver._RTCRtpReceiver__timestamp_mapper.map(frame.timestamp)
                codec = receiver._RTCRtpReceiver__codecs[frame.payload_type]
                receiver._RTCRtpReceiver__decoder_queue.put((codec, frame))
        original_stop()

    receiver.receive = receive
    receiver._RTCRtpReceiver__stop_decoder = stop_decoder
