"""TTS 服务核心：确定性"纯音"（tone）语音合成 mock。

本模块用标准库实现一个可预测的 TTS 模型：把请求文本映射为固定参数的
正弦波 PCM 音频，按 20 ms 帧切成若干 AudioChunk 异步产出：
  - 输出格式固定为 24 kHz / 单声道 / PCM_S16LE / 20 ms 帧；
  - 每个 chunk 的波形由 TtsScenario 中的频率 / 振幅 / 相位精确决定，
    因此同一剧本产出的字节序列完全可复现（可用于端到端比对）；
  - 支持按 synthesis_id 取消正在进行的合成。
"""

from __future__ import annotations

import asyncio
import math
import struct
from dataclasses import dataclass, field
from enum import StrEnum

# 优先使用 monorepo 公共错误类型；未安装 avastack_common 时退化到最小内联
# 实现，保证核心在隔离的包冒烟测试中仍可导入（原 try/except 结构保留）。
try:
    from avastack_common.errors import AvaStackError, ErrorCode
except ImportError:  # pragma: no cover - isolated package smoke tests only

    # 最小化错误码枚举：只保留核心用到的两个错误类别。
    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        INTERNAL = "INTERNAL"

    # 最小化异常类型：携带错误码与人类可读消息。
    class AvaStackError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


# ---------------------------------------------------------------------------
# 音频格式常量：整个 TTS mock 统一使用 24 kHz / 单声道 / PCM_S16LE / 20 ms。
# 24 kHz 高于语音带宽需求，且能容纳下方正弦波频率的奈奎斯特条件。
# ---------------------------------------------------------------------------
# 采样率：24 kHz。
TTS_SAMPLE_RATE_HZ = 24_000
# 声道数：单声道。
TTS_CHANNELS = 1
# 每帧时长：20 ms。
TTS_FRAME_DURATION_MS = 20
# 每帧采样点数：采样率 × 帧时长 ÷ 1000 = 480 个采样点。
TTS_SAMPLES_PER_FRAME = TTS_SAMPLE_RATE_HZ * TTS_FRAME_DURATION_MS // 1000
# 每帧字节数：S16LE 每采样点 2 字节，即 480 × 2 = 960 字节。
TTS_BYTES_PER_FRAME = TTS_SAMPLES_PER_FRAME * 2
# 编码名称：小端有符号 16 位 PCM。
TTS_ENCODING = "PCM_S16LE"


# ---------------------------------------------------------------------------
# AudioFormat：音频格式描述（与协议层的 AudioFormat 一一对应）。
# sample_rate 属性提供无后缀的别名，方便按 Hz 语义取值。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AudioFormat:
    encoding: str = TTS_ENCODING
    sample_rate_hz: int = TTS_SAMPLE_RATE_HZ
    channels: int = TTS_CHANNELS
    frame_duration_ms: int = TTS_FRAME_DURATION_MS

    # 便捷属性：sample_rate 是 sample_rate_hz 的别名。
    @property
    def sample_rate(self) -> int:
        return self.sample_rate_hz


# ---------------------------------------------------------------------------
# SynthesisRequest：一次文本合成的请求对象（frozen，不可变）。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SynthesisRequest:
    # 合成任务唯一标识（取消 / 去重 / 日志依赖）。
    synthesis_id: str
    # 音色标识（mock 不区分音色，仅透传以保持调用形状）。
    voice_id: str
    # 待合成的文本（必须非空，见 _validate_request）。
    text: str
    # 语速倍率（默认 1.0；mock 中不实际影响音频，仅作参数校验）。
    speaking_rate: float = 1.0
    # 目标输出格式（默认 24 kHz 单声道 PCM_S16LE）。
    target_audio_format: AudioFormat = field(default_factory=AudioFormat)
    # 分段索引：长文本分段合成时的段号（从 0 开始）。
    segment_index: int = 0
    # 合成轮次编号（从 1 开始）。
    generation: int = 1


# ---------------------------------------------------------------------------
# TtsScenario：一次脚本化合成的"剧本"与故障控制参数。
# 波形参数（频率 / 振幅 / 相位）共同决定每个 chunk 的 PCM 字节，保证确定性。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TtsScenario:
    # 输出的音频块数量（每块 20 ms）。
    chunk_count: int = 3
    # 正弦波频率：默认 440 Hz（标准音 A4），必须低于奈奎斯特频率 12 kHz。
    frequency_hz: float = 440.0
    # 振幅（0~1 的比例）：默认 0.22，映射为 S16 幅值约 ±7209。
    amplitude: float = 0.22
    # 相位偏移（弧度）：用于对齐不同分段之间的波形相位。
    phase_offset: float = 0.0
    # 首个 chunk 前的延迟（毫秒），模拟首块延迟。
    first_chunk_delay_ms: int = 0
    # 相邻 chunk 之间的间隔（毫秒），模拟推理节奏。
    chunk_interval_ms: int = 0
    # 故障注入：产出这么多块之后抛错；None 表示不注入。
    error_after_chunks: int | None = None
    # 注入错误的描述信息与错误码。
    error_message: str = "scripted TTS failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    # 便捷属性：chunks 是 chunk_count 的别名。
    @property
    def chunks(self) -> int:
        return self.chunk_count

    # 构造后校验：块数必须为正、频率必须在可听奈奎斯特范围内、振幅必须
    # 位于 (0, 1]、延迟与计数字段必须非负，否则立即拒绝。
    def __post_init__(self) -> None:
        if self.chunk_count <= 0:
            raise ValueError("chunk_count must be positive")
        if not 0.0 < self.frequency_hz < TTS_SAMPLE_RATE_HZ / 2:
            raise ValueError("frequency_hz must be within the audible Nyquist range")
        if not 0.0 < self.amplitude <= 1.0:
            raise ValueError("amplitude must be greater than zero and at most one")
        if self.first_chunk_delay_ms < 0 or self.chunk_interval_ms < 0:
            raise ValueError("TTS delays must be non-negative")
        if self.error_after_chunks is not None and self.error_after_chunks < 0:
            raise ValueError("error_after_chunks must be non-negative")


# ---------------------------------------------------------------------------
# AudioChunk：一段 20 ms 的合成音频（不可变）。
# media_timestamp_samples 以采样点为单位、从 0 起连续递增；
# end_of_stream 标记最后一帧（方便下游立即收尾）。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AudioChunk:
    # 所属合成任务标识。
    synthesis_id: str
    # 块序号（从 1 开始）。
    sequence: int
    # 媒体时间戳（采样点数单位）。
    media_timestamp_samples: int
    # PCM 数据：一帧（20 ms / 960 字节）的 S16LE 采样。
    pcm: bytes
    # 音频格式描述（默认即本 mock 唯一支持的格式）。
    format: AudioFormat = field(default_factory=AudioFormat)
    # 是否流结束：最后一帧为 True。
    end_of_stream: bool = False
    # 合成轮次编号。
    generation: int = 1

    # 便捷属性：audio_format 是 format 的别名。
    @property
    def audio_format(self) -> AudioFormat:
        return self.format

    # 便捷属性：是否流结束。
    @property
    def is_eos(self) -> bool:
        return self.end_of_stream


# 单次合成的运行期状态：cancelled 事件用于跨异步任务传播取消信号。
@dataclass(slots=True)
class _SynthesisState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


class ToneTTS:
    """Generate deterministic PCM chunks for one synthesis request at a time."""

    # 构造：可注入自定义剧本（scenario）；delay_ms 为全局附加延迟；
    # max_active_syntheses 限制并发合成数。
    def __init__(
        self,
        scenario: TtsScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_syntheses: int = 128,
    ) -> None:
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_syntheses <= 0:
            raise ValueError("max_active_syntheses must be positive")
        self.scenario = scenario or TtsScenario()
        self.delay_ms = delay_ms
        # 活跃合成注册表：synthesis_id -> 运行期状态。
        self._syntheses: dict[str, _SynthesisState] = {}
        self._max_active_syntheses = max_active_syntheses
        # 统计用：本实例累计产出的音频块总数。
        self.emitted_chunks = 0

    # 取消一次合成：置位取消事件。此后所有已排定/未排定的事件都会被抑制。
    async def cancel(self, synthesis_id: str) -> None:
        state = self._syntheses.get(synthesis_id)
        if state is not None:
            state.cancelled.set()

    # close 是 cancel 的别名：统一"关闭即取消"的资源管理习惯。
    async def close(self, synthesis_id: str) -> None:
        await self.cancel(synthesis_id)

    # 合成入口：接受 SynthesisRequest 或字符串（字符串被当作待合成文本，
    # 供冒烟测试使用）；传入对象时也可用可选参数覆盖字段。
    def synthesize(
        self,
        request: SynthesisRequest | str,
        *,
        synthesis_id: str | None = None,
        voice_id: str = "test-voice",
        generation: int = 1,
        target_audio_format: AudioFormat | None = None,
    ):
        """Return a cancellable async iterator of :class:`AudioChunk` objects."""

        # 字符串简写：用默认参数补齐 SynthesisRequest 的其余字段。
        if isinstance(request, str):
            request = SynthesisRequest(
                synthesis_id=synthesis_id or "synthesis-1",
                voice_id=voice_id,
                text=request,
                target_audio_format=target_audio_format or AudioFormat(),
                generation=generation,
            )
        # 若传入对象且给出了覆盖参数，则以"未覆盖字段沿用原值"的方式重建
        # 请求（frozen 对象不可原地修改）。
        elif synthesis_id is not None or target_audio_format is not None:
            request = SynthesisRequest(
                synthesis_id=synthesis_id or request.synthesis_id,
                voice_id=request.voice_id,
                text=request.text,
                speaking_rate=request.speaking_rate,
                target_audio_format=target_audio_format or request.target_audio_format,
                segment_index=request.segment_index,
                generation=request.generation,
            )
        return self._synthesize(request)

    # stream 是 synthesize 的别名：所有模型 mock 统一以"流"的形式对外暴露。
    stream = synthesize

    # 核心实现：一个异步生成器，逐块产出 20 ms 的 PCM 音频。
    async def _synthesize(self, request: SynthesisRequest):
        # 前置校验：请求字段必须合法（见 _validate_request）。
        self._validate_request(request)
        # 并发上限与重复激活检查：与 ASR / LLM 核心保持一致的策略。
        if (
            len(self._syntheses) >= self._max_active_syntheses
            and request.synthesis_id not in self._syntheses
        ):
            raise AvaStackError(ErrorCode.INTERNAL, "TTS mock active synthesis limit reached")
        if request.synthesis_id in self._syntheses:
            raise AvaStackError(
                ErrorCode.INTERNAL,
                f"TTS synthesis {request.synthesis_id!r} is already active",
            )
        # 注册合成状态。
        state = _SynthesisState()
        self._syntheses[request.synthesis_id] = state
        try:
            # 首块前的延迟（模拟首块延迟），期间可被取消。
            await self._delay(self.scenario.first_chunk_delay_ms)
            if state.cancelled.is_set():
                return
            # 逐块产出：故障注入检查在产出之前，保证错误时序确定。
            for index in range(self.scenario.chunk_count):
                if (
                    self.scenario.error_after_chunks is not None
                    and index >= self.scenario.error_after_chunks
                ):
                    raise AvaStackError(self.scenario.error_code, self.scenario.error_message)
                # 第一块之前不等待间隔，之后每块之间等待 chunk_interval_ms。
                if index:
                    await self._delay(self.scenario.chunk_interval_ms)
                # 每个产出点都检查取消：取消后立即结束，不产出任何事件。
                if state.cancelled.is_set():
                    return
                sequence = index + 1
                chunk = AudioChunk(
                    synthesis_id=request.synthesis_id,
                    sequence=sequence,
                    media_timestamp_samples=index * TTS_SAMPLES_PER_FRAME,
                    pcm=self._tone_pcm(index),
                    format=AudioFormat(),
                    end_of_stream=index == self.scenario.chunk_count - 1,
                    generation=request.generation,
                )
                self.emitted_chunks += 1
                yield chunk
        finally:
            # 无论正常结束、抛错还是生成器被关闭，都置位取消并注销状态，
            # 防止迟到事件被发布。
            state.cancelled.set()
            self._syntheses.pop(request.synthesis_id, None)

    # 请求校验：标识非空、文本非空、轮次从 1 开始、语速为正、目标格式
    # 必须与本 mock 唯一支持的格式一致。
    @staticmethod
    def _validate_request(request: SynthesisRequest) -> None:
        if not request.synthesis_id:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "synthesis_id must not be empty")
        if not request.voice_id:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "voice_id must not be empty")
        if not request.text or not request.text.strip():
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "TTS text must not be empty")
        if request.generation < 1:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if request.speaking_rate <= 0.0:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "speaking_rate must be positive")
        fmt = request.target_audio_format
        if (
            fmt.encoding.upper() != TTS_ENCODING
            or fmt.sample_rate_hz != TTS_SAMPLE_RATE_HZ
            or fmt.channels != TTS_CHANNELS
            or fmt.frame_duration_ms != TTS_FRAME_DURATION_MS
        ):
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                "TTS output must be 24 kHz mono PCM_S16LE with 20 ms frames",
            )

    # 统一延迟实现：全局延迟与剧本延迟叠加后异步睡眠。
    async def _delay(self, delay_ms: int) -> None:
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)

    # 生成第 chunk_index 块的 PCM 字节：
    # 按 24 kHz 采样率、剧本给定的频率 / 振幅 / 相位计算正弦波采样值，
    # 量化到 16 位有符号整数后以小端序打包。由于参数确定，输出字节可复现。
    def _tone_pcm(self, chunk_index: int) -> bytes:
        # 本块在全局时间轴上的起始采样点序号。
        sample_start = chunk_index * TTS_SAMPLES_PER_FRAME
        # 振幅从比例换算为 S16 幅值（32767 为 16 位有符号最大值）。
        scale = int(round(self.scenario.amplitude * 32767))
        # 逐采样点计算正弦波：phase_offset + 2π·f·t / fs。
        values = [
            int(
                round(
                    scale
                    * math.sin(
                        self.scenario.phase_offset
                        + 2.0 * math.pi * self.scenario.frequency_hz * sample / TTS_SAMPLE_RATE_HZ
                    )
                )
            )
            for sample in range(sample_start, sample_start + TTS_SAMPLES_PER_FRAME)
        ]
        # 以 S16LE（<...h）格式打包为一帧的字节序列。
        return struct.pack(f"<{TTS_SAMPLES_PER_FRAME}h", *values)


# 兼容别名：为不同命名风格（ToneTTS / ToneTts / ToneTtsModel）提供同一实现。
ToneTts = ToneTTS
ToneTtsModel = ToneTTS
