from __future__ import annotations

import asyncio
import math
import struct
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TypeVar

# ---------------------------------------------------------------------------
# 脚本化语音转换（Voice Conversion）核心：确定性的 16 kHz -> 24 kHz PCM 转换器。
# ---------------------------------------------------------------------------
# 设计要点：
#   * 纯模拟：不做任何模型推理，转换结果是输入样本的确定性函数
#     （线性插值重采样 + 增益 + 正弦标记音），保证测试可复现；
#   * 连续流式转换：以 20 ms 帧为单位逐帧消费输入、逐块产出输出，
#     支持异步拉取式消费（async for），配合一帧前瞻标记流结束；
#   * 并发与取消：每条语音流（voice_stream_id）有独立的取消事件，
#     支持流级 cancel / close 与活跃流上限控制；
#   * 故障注入：剧本（VoiceConversionScenario）可指定延迟、节流与
#     在指定帧数后抛错，用于覆盖测试中的媒体 / 异常分支。
# 错误码优先从 avastack_common 导入；下方 try/except 分支仅在把本包作为
# 孤立包做冒烟测试（无 avastack-common 依赖）时提供最小回退定义。
# ---------------------------------------------------------------------------
try:
    from avastack_common.errors import AvaStackError, ErrorCode
except ImportError:  # pragma: no cover - isolated package smoke tests only

    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        MODEL_NOT_SUPPORTED = "MODEL_NOT_SUPPORTED"
        INTERNAL = "INTERNAL"

    class AvaStackError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


# ---- 媒体格式常量：输入 16 kHz、输出 24 kHz、单声道、20 ms 帧、PCM_S16LE。
# 帧采样点数与字节数均由采样率 x 帧时长推导，保证按帧切分与校验的确定性。
INPUT_SAMPLE_RATE_HZ = 16_000
OUTPUT_SAMPLE_RATE_HZ = 24_000
CHANNELS = 1
FRAME_DURATION_MS = 20
INPUT_SAMPLES_PER_FRAME = INPUT_SAMPLE_RATE_HZ * FRAME_DURATION_MS // 1000
OUTPUT_SAMPLES_PER_FRAME = OUTPUT_SAMPLE_RATE_HZ * FRAME_DURATION_MS // 1000
INPUT_BYTES_PER_FRAME = INPUT_SAMPLES_PER_FRAME * 2
OUTPUT_BYTES_PER_FRAME = OUTPUT_SAMPLES_PER_FRAME * 2
ENCODING = "PCM_S16LE"


@dataclass(frozen=True, slots=True)
class AudioFormat:
    """描述一路音频流的格式约定（编码 / 采样率 / 声道数 / 帧时长）。

    所有字段都有默认值，默认即"24 kHz 单声道 PCM_S16LE、20 ms 帧"，
    也就是本模拟器的标准输出格式；``sample_rate`` 属性提供采样率的别名访问。
    """
    encoding: str = ENCODING
    sample_rate_hz: int = OUTPUT_SAMPLE_RATE_HZ
    channels: int = CHANNELS
    frame_duration_ms: int = FRAME_DURATION_MS

    @property
    def sample_rate(self) -> int:
        return self.sample_rate_hz


@dataclass(frozen=True, slots=True)
class VoiceConversionAudioFrame:
    """输入给转换器的一帧音频（不可变）。

    字段含义：
      * ``pcm``: 原始 PCM_S16LE 小端字节数据，一帧固定为 20 ms；
      * ``sequence``: 帧序号，从 1 开始且必须连续（用于检测丢帧 / 乱序）；
      * ``media_timestamp_samples``: 媒体时间戳（采样点为单位），可为空；
      * ``sample_rate_hz`` / ``channels`` / ``frame_duration_ms`` / ``encoding``:
        本帧的格式描述，用于与约定的输入格式核对；
      * ``end_of_stream``: 置位表示这是流中的最后一帧（EOS）。
    ``timestamp_samples`` 属性在时间戳缺失时回退为 0。
    """
    pcm: bytes
    sequence: int = 1
    media_timestamp_samples: int | None = None
    sample_rate_hz: int = INPUT_SAMPLE_RATE_HZ
    channels: int = CHANNELS
    frame_duration_ms: int = FRAME_DURATION_MS
    encoding: str = ENCODING
    end_of_stream: bool = False

    @property
    def timestamp_samples(self) -> int:
        return 0 if self.media_timestamp_samples is None else self.media_timestamp_samples


@dataclass(frozen=True, slots=True)
class VoiceConversionStart:
    """启动一次语音转换流所需的一次性参数（不可变）。

    ``voice_stream_id`` 标识一路独立的语音流，服务端据此做并发与取消管理；
    ``voice_conversion_profile_id`` 选择转换配置（如 test）；
    ``input_format`` / ``output_format`` 声明输入 / 输出格式；
    ``generation`` 表示代际（generation），用于配合打断（interrupt）语义。
    """
    voice_stream_id: str
    voice_conversion_profile_id: str = "test"
    input_format: AudioFormat = field(
        default_factory=lambda: AudioFormat(
            encoding=ENCODING,
            sample_rate_hz=INPUT_SAMPLE_RATE_HZ,
            channels=CHANNELS,
            frame_duration_ms=FRAME_DURATION_MS,
        )
    )
    output_format: AudioFormat = field(default_factory=AudioFormat)
    generation: int = 1


@dataclass(frozen=True, slots=True)
class VoiceConversionScenario:
    """脚本化转换的剧本：定义一次转换过程的确定性行为。

    通过调节这些参数可以让测试复现特定的媒体 / 故障场景：
      * ``supported_profiles``: 允许使用的转换配置名集合；
      * ``gain``: 输出幅度增益（0 < gain <= 2.0）；
      * ``marker_level`` / ``marker_hz``: 叠加在输出上的正弦标记音的幅度与频率，
        用于在测试中通过幅值 / 频谱特征识别"转换确实发生了"；
      * ``first_chunk_delay_ms`` / ``chunk_interval_ms``: 首块延迟与块间延迟，
        模拟真实推理的时延与节流；
      * ``error_after_frames`` / ``error_message`` / ``error_code``:
        在第 N 帧之后主动抛出指定错误，用于故障注入测试。
    ``__post_init__`` 在构造时校验上述参数的合法性。
    """
    supported_profiles: tuple[str, ...] = ("test", "test-robot", "default")
    gain: float = 0.82
    marker_level: int = 777
    marker_hz: float = 777.0
    first_chunk_delay_ms: int = 0
    chunk_interval_ms: int = 0
    error_after_frames: int | None = None
    error_message: str = "scripted voice conversion failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    def __post_init__(self) -> None:
        if not self.supported_profiles:
            raise ValueError("at least one VC profile must be supported")
        if not 0.0 < self.gain <= 2.0:
            raise ValueError("gain must be greater than zero and at most two")
        if not 0 <= self.marker_level <= 32_767:
            raise ValueError("marker_level must fit in a signed PCM sample")
        if not 0.0 < self.marker_hz < OUTPUT_SAMPLE_RATE_HZ / 2:
            raise ValueError("marker_hz must be within the output Nyquist range")
        if self.first_chunk_delay_ms < 0 or self.chunk_interval_ms < 0:
            raise ValueError("VC delays must be non-negative")
        if self.error_after_frames is not None and self.error_after_frames < 0:
            raise ValueError("error_after_frames must be non-negative")


@dataclass(frozen=True, slots=True)
class AudioChunk:
    """转换器输出的一块音频结果（拉取式迭代的产出单元，不可变）。

    ``voice_stream_id`` 与 ``sequence`` 标识块所属的流与顺序；
    ``media_timestamp_samples`` 为输出媒体时间戳（按 24 kHz 采样点计）；
    ``pcm`` 为转换后的 PCM 数据；``format`` 描述输出格式；
    ``end_of_stream`` 表示末块；``generation`` 透传启动时的代际。
    ``stream_id`` / ``audio_format`` / ``is_eos`` 为别名属性，便于调用方使用。
    """
    voice_stream_id: str
    sequence: int
    media_timestamp_samples: int
    pcm: bytes
    format: AudioFormat = field(default_factory=AudioFormat)
    end_of_stream: bool = False
    generation: int = 1

    @property
    def stream_id(self) -> str:
        return self.voice_stream_id

    @property
    def audio_format(self) -> AudioFormat:
        return self.format

    @property
    def is_eos(self) -> bool:
        return self.end_of_stream


@dataclass(slots=True)
class _VoiceStreamState:
    """单条语音流的内部运行状态。

    目前仅保存一个 ``cancelled`` 事件：调用方取消该流时置位，
    转换循环会在下一个帧边界检查并提前结束（配合 finally 清理活跃流表）。
    """
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


_FrameInput = TypeVar("_FrameInput")


# ---------------------------------------------------------------------------
# ScriptedVoiceConversion：脚本化语音转换器（转换引擎本体）。
# ---------------------------------------------------------------------------
# 有状态：按语音流维护取消事件；对外暴露 convert / stream（别名）拉取式
# 异步迭代接口，以及 cancel / close 生命周期控制。
class ScriptedVoiceConversion:
    """Stateful deterministic 16 kHz to 24 kHz PCM converter."""

    def __init__(
        self,
        scenario: VoiceConversionScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_streams: int = 128,
    ) -> None:
        """构造转换器。

        参数：
          * ``scenario``: 剧本；缺省时使用默认剧本 VoiceConversionScenario()；
          * ``delay_ms``: 所有流统一的额外基础延迟（叠加在剧本延迟之上）；
          * ``max_active_streams``: 并发活跃流上限，防止无界增长。
        构造时对两个数值参数做合法性校验。
        """
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_streams <= 0:
            raise ValueError("max_active_streams must be positive")
        self.scenario = scenario or VoiceConversionScenario()
        self.delay_ms = delay_ms
        self._streams: dict[str, _VoiceStreamState] = {}
        self._max_active_streams = max_active_streams
        self.emitted_chunks = 0

    async def cancel(self, voice_stream_id: str) -> None:
        """取消指定语音流的转换（置位其取消事件）。

        取消后该流会在下一个帧边界提前结束；流不存在时静默忽略。
        """
        state = self._streams.get(voice_stream_id)
        if state is not None:
            state.cancelled.set()

    async def close(self, voice_stream_id: str) -> None:
        """关闭指定语音流：当前实现即取消该流（幂等）。"""
        await self.cancel(voice_stream_id)

    def convert(
        self,
        frames: AsyncIterable[VoiceConversionAudioFrame | bytes]
        | Iterable[VoiceConversionAudioFrame | bytes],
        *,
        voice_stream_id: str = "voice-stream-1",
        profile_id: str = "test",
        generation: int = 1,
        start: VoiceConversionStart | None = None,
        voice_conversion_profile_id: str | None = None,
        input_format: AudioFormat | None = None,
        output_format: AudioFormat | None = None,
    ):
        """Return a pull-based async iterator of converted PCM chunks."""

        # 参数归一化（1/2）：调用方可用多种方式表达同一组参数，这里消除冲突。
        # 显式传入的 voice_conversion_profile_id 与 profile_id 不一致时报错，
        # 否则以后者为准。
        if voice_conversion_profile_id is not None:
            if profile_id != "test" and profile_id != voice_conversion_profile_id:
                raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "VC profile id conflicts")
            profile_id = voice_conversion_profile_id
        # 参数归一化（2/2）：提供了 VoiceConversionStart 时，流 ID / 配置 / 代际
        # 一律以 start 为准，并校验其输入 / 输出格式；否则仅校验单独传入的格式。
        if start is not None:
            if voice_stream_id != "voice-stream-1" and voice_stream_id != start.voice_stream_id:
                raise AvaStackError(
                    ErrorCode.INVALID_ARGUMENT,
                    "voice stream id conflicts with start",
                )
            voice_stream_id = start.voice_stream_id
            profile_id = start.voice_conversion_profile_id
            generation = start.generation
            self._validate_format(start.input_format, INPUT_SAMPLE_RATE_HZ, "input")
            self._validate_format(start.output_format, OUTPUT_SAMPLE_RATE_HZ, "output")
        else:
            if input_format is not None:
                self._validate_format(input_format, INPUT_SAMPLE_RATE_HZ, "input")
            if output_format is not None:
                self._validate_format(output_format, OUTPUT_SAMPLE_RATE_HZ, "output")
        return self._convert(
            frames,
            voice_stream_id=voice_stream_id,
            profile_id=profile_id,
            generation=generation,
        )

    # stream 是 convert 的别名：语义上等价于"打开一路转换流"。
    stream = convert

    async def _convert(
        self,
        frames: AsyncIterable[VoiceConversionAudioFrame | bytes]
        | Iterable[VoiceConversionAudioFrame | bytes],
        *,
        voice_stream_id: str,
        profile_id: str,
        generation: int,
    ):
        """convert 的内部实现：真正驱动流式转换的异步生成器。

        本协程是一个拉取式异步迭代器：调用方每 __anext__ 一次就消费一个
        输出块；转换逻辑逐帧从输入迭代器拉取并转换，借助一帧前瞻在源耗尽
        时把最后一个块标记为 EOS（见循环内注释）。前置校验通过后登记活跃
        流；无论正常结束、取消还是异常，finally 都会置位取消事件并清理
        活跃流表，保证不泄漏。
        """
        if not voice_stream_id:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "voice_stream_id must not be empty")
        if generation < 1:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if profile_id not in self.scenario.supported_profiles:
            raise AvaStackError(
                ErrorCode.MODEL_NOT_SUPPORTED,
                f"voice conversion profile {profile_id!r} is not supported",
            )
        # 并发上限与重复流检测：同一流 ID 不可同时活跃，避免资源无界增长。
        if len(self._streams) >= self._max_active_streams and voice_stream_id not in self._streams:
            raise AvaStackError(ErrorCode.INTERNAL, "VC mock active stream limit reached")
        if voice_stream_id in self._streams:
            raise AvaStackError(
                ErrorCode.INTERNAL,
                f"VC stream {voice_stream_id!r} is already active",
            )
        # 登记活跃流并创建该流的取消状态。
        state = _VoiceStreamState()
        self._streams[voice_stream_id] = state
        # pending 保存"上一帧"的转换结果：借助一帧前瞻，在源结束时能
        # 把恰好最后一个输出块标记为 EOS，而无需缓存整条流。
        pending: AudioChunk | None = None
        frame_count = 0
        try:
            # 先按剧本延迟首块（模拟模型首包时延）。
            await self._delay(self.scenario.first_chunk_delay_ms)
            if state.cancelled.is_set():
                return
            # ---- 主转换循环：逐帧拉取输入，转换为输出块并产出。
            async for raw_frame in self._iterate(frames):
                if state.cancelled.is_set():
                    return
                frame = self._coerce_frame(raw_frame, frame_count + 1)
                frame_count += 1
                # 剧本故障注入：帧数超过阈值后按剧本抛出指定错误。
                if (
                    self.scenario.error_after_frames is not None
                    and frame_count > self.scenario.error_after_frames
                ):
                    raise AvaStackError(self.scenario.error_code, self.scenario.error_message)
                # 转换当前帧：输出块的时间戳按 24 kHz 采样率连续推进。
                converted = AudioChunk(
                    voice_stream_id=voice_stream_id,
                    sequence=frame_count,
                    media_timestamp_samples=(frame_count - 1) * OUTPUT_SAMPLES_PER_FRAME,
                    pcm=self._convert_pcm(frame.pcm, frame_count - 1),
                    format=AudioFormat(),
                    end_of_stream=False,
                    generation=generation,
                )
                # 一帧前瞻：先产出"上一帧"的结果（按剧本节流），当前帧暂存。
                if pending is not None:
                    await self._delay(self.scenario.chunk_interval_ms)
                    if state.cancelled.is_set():
                        return
                    self.emitted_chunks += 1
                    yield pending
                # 缓存当前帧，等待下一帧到来或流结束再产出。
                pending = converted
                # 输入帧声明 EOS：给暂存帧补上 EOS 标记后作为末块产出并结束。
                if frame.end_of_stream:
                    pending = replace(pending, end_of_stream=True)
                    await self._delay(self.scenario.chunk_interval_ms if frame_count > 1 else 0)
                    if state.cancelled.is_set():
                        return
                    self.emitted_chunks += 1
                    yield pending
                    pending = None
                    break

            if state.cancelled.is_set():
                return
            # 源迭代器自然耗尽：把最后一个暂存帧补上 EOS 标记后产出，
            # 保证"末块必带 EOS"（源未显式声明 EOS 也能正确收尾）。
            if pending is not None:
                # One-frame look-ahead lets an exhausted source mark exactly
                # its final output chunk as EOS without buffering the stream.
                pending = replace(pending, end_of_stream=True)
                await self._delay(self.scenario.chunk_interval_ms if frame_count > 1 else 0)
                if state.cancelled.is_set():
                    return
                self.emitted_chunks += 1
                yield pending
        # 无论正常结束、取消还是异常：置位取消事件并从活跃流表移除，避免泄漏。
        finally:
            state.cancelled.set()
            self._streams.pop(voice_stream_id, None)

    async def _delay(self, delay_ms: int) -> None:
        """统一延迟入口：基础延迟 + 剧本延迟之和为正时休眠对应秒数。"""
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)

    @staticmethod
    async def _iterate(
        frames: AsyncIterable[_FrameInput] | Iterable[_FrameInput],
    ) -> AsyncIterator[_FrameInput]:
        """把异步可迭代或普通可迭代统一归一化为异步迭代器。

        异步源直接逐项产出；同步源逐项产出并在每项之间让出事件循环
        （asyncio.sleep(0)），避免长同步序列阻塞事件循环。
        """
        if hasattr(frames, "__aiter__"):
            async for frame in frames:  # type: ignore[union-attr]
                yield frame
            return
        # 同步源：逐项产出并在每项之间让出事件循环，避免阻塞。
        for frame in frames:  # type: ignore[union-attr]
            yield frame
            await asyncio.sleep(0)

    @staticmethod
    def _validate_format(audio_format: AudioFormat, sample_rate_hz: int, label: str) -> None:
        """校验某侧（输入 / 输出）格式是否严格匹配约定。

        约定为：给定采样率的单声道 PCM_S16LE、20 ms 帧。不匹配时抛出
        INVALID_ARGUMENT；label 用于错误消息中的方向描述（input / output）。
        """
        if (
            audio_format.encoding.upper() != ENCODING
            or audio_format.sample_rate_hz != sample_rate_hz
            or audio_format.channels != CHANNELS
            or audio_format.frame_duration_ms != FRAME_DURATION_MS
        ):
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                f"VC {label} format must be {sample_rate_hz} Hz mono PCM_S16LE with 20 ms frames",
            )

    @classmethod
    def _coerce_frame(
        cls,
        raw: VoiceConversionAudioFrame | bytes,
        expected_sequence: int,
    ) -> VoiceConversionAudioFrame:
        """把原始输入（裸字节或任意帧对象）规范化为 VoiceConversionAudioFrame。

        裸字节按输入约定直接构造帧；其它帧类型（如 common 层的 AudioChunk）
        尝试从对象自身或其后备 format 属性提取各字段并重建。随后统一校验：
        帧序号连续、格式匹配、PCM 长度恰为 20 ms、时间戳连续、PCM 可解包。
        """
        if isinstance(raw, (bytes, bytearray, memoryview)):
            # 裸 PCM 字节：按输入约定构造帧。
            frame = VoiceConversionAudioFrame(bytes(raw), sequence=expected_sequence)
        else:
            frame = raw
        if not isinstance(frame, VoiceConversionAudioFrame):
            # 其它帧类型：尽力从对象属性（或其 format）提取字段后重建。
            try:
                source_format = getattr(frame, "format", None)

                # 字段取值辅助：对象自身有值则用，否则回退到其 format 属性。
                def frame_value(name: str) -> object:
                    value = getattr(frame, name, None)
                    if value is not None:
                        return value
                    if source_format is None:
                        raise AttributeError(name)
                    return getattr(source_format, name)

                frame = VoiceConversionAudioFrame(
                    bytes(frame.pcm),
                    sequence=int(frame.sequence),
                    media_timestamp_samples=getattr(frame, "media_timestamp_samples", None),
                    sample_rate_hz=int(frame_value("sample_rate_hz")),
                    channels=int(frame_value("channels")),
                    frame_duration_ms=int(frame_value("frame_duration_ms")),
                    encoding=str(frame_value("encoding")),
                    end_of_stream=bool(getattr(frame, "end_of_stream", False)),
                )
            except (AttributeError, TypeError, ValueError) as exc:
                raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "invalid VC audio frame") from exc
        # 帧序号必须与期望值一致（保证输入流连续，无丢帧 / 乱序）。
        if frame.sequence != expected_sequence:
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                "VC sequence must be contiguous: "
                f"expected {expected_sequence}, got {frame.sequence}",
            )
        # 校验帧的格式描述与输入约定一致。
        cls._validate_format(
            AudioFormat(
                encoding=frame.encoding,
                sample_rate_hz=frame.sample_rate_hz,
                channels=frame.channels,
                frame_duration_ms=frame.frame_duration_ms,
            ),
            INPUT_SAMPLE_RATE_HZ,
            "input",
        )
        # 每帧 PCM 必须恰好为 20 ms（16 kHz 采样率 x 2 字节 / 采样）。
        if len(frame.pcm) != INPUT_BYTES_PER_FRAME:
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                "VC input PCM must contain exactly 20 ms",
            )
        # 媒体时间戳必须按输入采样率连续推进（校验时基连续性）。
        expected_timestamp = (expected_sequence - 1) * INPUT_SAMPLES_PER_FRAME
        if (
            frame.media_timestamp_samples is not None
            and frame.media_timestamp_samples != expected_timestamp
        ):
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "VC input timebase must be continuous")
        # 尝试按 S16LE 小端解包，验证 PCM 数据字节数与对齐均合法。
        try:
            struct.unpack(f"<{INPUT_SAMPLES_PER_FRAME}h", frame.pcm)
        except struct.error as exc:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "invalid VC PCM_S16LE frame") from exc
        return frame

    def _convert_pcm(self, pcm: bytes, frame_index: int) -> bytes:
        """单帧 PCM 转换：16 kHz -> 24 kHz 线性插值 + 增益 + 正弦标记音。

        输出帧采样点数为 OUTPUT_SAMPLES_PER_FRAME（480 点 = 20 ms @ 24 kHz）；
        结果 clamp 到 16 位有符号整数范围后按小端打包返回。
        """
        source = struct.unpack(f"<{INPUT_SAMPLES_PER_FRAME}h", pcm)
        output: list[int] = []
        for offset in range(OUTPUT_SAMPLES_PER_FRAME):
            # 16 kHz -> 24 kHz linear interpolation on each independent frame;
            # because all frames are exactly 20 ms this preserves the output
            # media timebase while keeping this mock deterministic.
            position = offset * (INPUT_SAMPLES_PER_FRAME - 1) / (OUTPUT_SAMPLES_PER_FRAME - 1)
            left = int(position)
            right = min(left + 1, INPUT_SAMPLES_PER_FRAME - 1)
            fraction = position - left
            value = source[left] + (source[right] - source[left]) * fraction
            # 叠加标记音：相位按全局输出采样序号推进（频率 / 幅度由剧本决定）。
            marker_phase = (
                2.0
                * 3.141592653589793
                * self.scenario.marker_hz
                * (frame_index * OUTPUT_SAMPLES_PER_FRAME + offset)
                / OUTPUT_SAMPLE_RATE_HZ
            )
            marker = round(self.scenario.marker_level * math.sin(marker_phase))
            # 应用增益并叠加标记音，得到转换后的采样值。
            transformed = round(value * self.scenario.gain + marker)
            # clamp 到 16 位有符号整数范围，防止溢出。
            output.append(max(-32768, min(32767, transformed)))
        return struct.pack(f"<{OUTPUT_SAMPLES_PER_FRAME}h", *output)


# 兼容别名：为不同调用方提供一致的命名（帧类型 / 转换器 / 模型）。
AudioFrame = VoiceConversionAudioFrame
ScriptedVoiceConverter = ScriptedVoiceConversion
ScriptedVoiceConversionModel = ScriptedVoiceConversion
