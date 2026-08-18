"""ASR 服务核心：确定性的脚本化（Scripted）语音识别模型 mock。

本模块不依赖任何生成代码或第三方模型权重，仅用标准库（asyncio / struct /
dataclasses / enum）实现行为完全可预测的 ASR 模型：
  - 输入为归一化的 16 kHz 单声道 PCM_S16LE 音频帧（每帧 20 ms）；
  - 输出为"拉取式"（pull-based）异步事件流：一个 SPEECH_START 边界、
    若干 PARTIAL（中间结果）、恰好一个 FINAL（最终结果）与一个
    SPEECH_END 边界；
  - 通过 AsrScenario 可精确控制脚本内容、时间延迟与故障注入，从而在
    单元测试与端到端测试中复现任意时序。
"""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterable, AsyncIterator, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeVar

# 优先使用 monorepo 公共错误类型（avastack_common）；当仅有本服务源码（未
# 安装 avastack_common）时，退化到下方的最小内联实现，保证核心在隔离的包
# 冒烟测试中仍可导入。try/except 结构及其上的英文注释为原有代码，保留。
try:  # The service core remains usable when only the service source is present.
    from avastack_common.errors import AvaStackError, ErrorCode
except ImportError:  # pragma: no cover - only useful for isolated package smoke tests

    # 最小化错误码枚举：只保留核心用到的两个错误类别（参数非法 / 内部错误）。
    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        INTERNAL = "INTERNAL"

    # 最小化异常类型：携带错误码与人类可读消息，与公共实现保持同一接口。
    class AvaStackError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


# ---------------------------------------------------------------------------
# 音频帧格式常量：整个 ASR mock 统一使用 16 kHz / 单声道 / PCM_S16LE /
# 20 ms 帧。这些常量同时被服务端（server.py）与测试代码引用，保证格式一致。
# ---------------------------------------------------------------------------
# 采样率：16 kHz（ASR 领域最常用的采样率）。
ASR_SAMPLE_RATE_HZ = 16_000
# 声道数：单声道。
ASR_CHANNELS = 1
# 每帧时长：20 ms（与常见 VAD/编解码帧长保持一致）。
ASR_FRAME_DURATION_MS = 20
# 每帧采样点数：采样率 × 帧时长 ÷ 1000 = 320 个采样点。
ASR_SAMPLES_PER_FRAME = ASR_SAMPLE_RATE_HZ * ASR_FRAME_DURATION_MS // 1000
# 每帧字节数：S16LE 编码下每个采样点占 2 字节，即 320 × 2 = 640 字节。
ASR_BYTES_PER_FRAME = ASR_SAMPLES_PER_FRAME * 2


# ASR 输出事件的类型枚举（StrEnum：成员值即字符串，便于序列化、日志与协议映射）。
# 由 ScriptedASR 保证的事件时序：SPEECH_START -> (PARTIAL)* -> FINAL -> SPEECH_END。
class AsrEventType(StrEnum):
    # 语音开始边界：标志一次语音段的起点。
    SPEECH_START = "SPEECH_START"
    # 中间（部分）识别结果：随着输入帧不断到达而逐条更新。
    PARTIAL = "ASR_PARTIAL"
    # 最终识别结果：该语音段的确定文本。
    FINAL = "ASR_FINAL"
    # 语音结束边界：标志该语音段的终点。
    SPEECH_END = "SPEECH_END"


# 语音边界类型：把 AsrEvent 中的边界事件映射为统一的"开始/结束"语义，
# 与 AsrEventType 中的 SPEECH_START / SPEECH_END 一一对应。
class SpeechBoundaryType(StrEnum):
    SPEECH_START = "SPEECH_START"
    SPEECH_END = "SPEECH_END"


# ---------------------------------------------------------------------------
# AsrAudioFrame：标准化后的 ASR 输入帧。
# 使用 frozen + slots 的 dataclass：实例不可变（frozen）、不生成 __dict__
# （slots），既防止调用方意外篡改，又节省内存、便于哈希与比较。
# 序列号（sequence）从 1 开始且必须严格连续；时间戳统一使用 16 kHz 采样
# 时钟，第一帧为 0。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AsrAudioFrame:
    """One normalized ASR input frame.

    `pcm` is required to contain exactly one 20 ms S16LE frame.  Timestamps
    use the 16 kHz sample clock and start at zero for the first frame.
    """

    # PCM 数据：恰好一帧（20 ms / 640 字节）的 S16LE 小端有符号 16 位采样。
    pcm: bytes
    # 帧序号：从 1 开始，要求严格连续（由 _coerce_frame 校验）。
    sequence: int = 1
    # 媒体时间戳（采样点数单位）；None 表示未提供，读取时按 0 处理。
    media_timestamp_samples: int | None = None
    # 采样率 / 声道 / 帧时长 / 编码：默认值即本 mock 唯一支持的格式。
    sample_rate_hz: int = ASR_SAMPLE_RATE_HZ
    channels: int = ASR_CHANNELS
    frame_duration_ms: int = ASR_FRAME_DURATION_MS
    encoding: str = "PCM_S16LE"
    # 是否流结束：为 True 时表示这是本流最后一帧（触发 FINAL/SPEECH_END 收尾）。
    end_of_stream: bool = False

    # 归一化的时间戳访问器：未显式提供媒体时间戳时返回 0（即第一帧的时钟起点）。
    @property
    def timestamp_samples(self) -> int:
        return 0 if self.media_timestamp_samples is None else self.media_timestamp_samples


# ---------------------------------------------------------------------------
# AsrScenario：一次脚本化识别的"剧本"与故障控制参数。
# 所有字段都有确定性的默认值，因此即使不配置也能得到完全可复现的输出；
# 单元测试可通过覆盖这些字段注入延迟、边界时刻与故障。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AsrScenario:
    """Deterministic script and fault controls for :class:`ScriptedASR`."""

    # 中间结果脚本：随输入帧逐条吐出，默认"你" -> "你好"。
    partials: tuple[str, ...] = ("你", "你好")
    # 最终结果文本。
    final: str = "你好"
    # 本场景唯一的 utterance 标识。
    utterance_id: str = "utterance-1"
    # 语音开始 / 结束边界对应的媒体时刻（毫秒），必须非负。
    speech_start_ms: int = 20
    speech_end_ms: int = 140
    # 各类事件的附加延迟（毫秒），用于模拟网络/推理耗时，必须非负。
    partial_delay_ms: int = 0
    final_delay_ms: int = 0
    boundary_delay_ms: int = 0
    # Raise after this many successfully consumed data frames.  `None` means
    # no injected error.  The stream remains deterministic because the error
    # is checked before producing its next event.
    # 故障注入：在成功消费这么多帧之后抛错；None 表示不注入错误。
    # 由于错误检查发生在产生下一个事件之前，整个流仍然是确定性的。
    error_after_frames: int | None = None
    # 注入错误的描述信息与错误码。
    error_message: str = "scripted ASR failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    # 构造后的参数校验：所有边界时刻 / 延迟 / 故障计数字段都必须非负，
    # 否则立即拒绝，避免运行时出现不可预期的时序。
    def __post_init__(self) -> None:
        if self.speech_start_ms < 0 or self.speech_end_ms < 0:
            raise ValueError("speech boundary times must be non-negative")
        for value in (
            self.partial_delay_ms,
            self.final_delay_ms,
            self.boundary_delay_ms,
        ):
            if value < 0:
                raise ValueError("delays must be non-negative")
        if self.error_after_frames is not None and self.error_after_frames < 0:
            raise ValueError("error_after_frames must be non-negative")


# ---------------------------------------------------------------------------
# AsrEvent：传输无关的 ASR 输出事件。
# 每次事件附带 revision（随事件递增的版本号），便于下游做乱序去重与对齐；
# generation 标识"第几次识别轮次"，用于区分重复识别。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AsrEvent:
    """Transport-independent ASR output event."""

    # 事件类型：边界 / 中间 / 最终。
    event_type: AsrEventType
    # 所属语音段标识。
    utterance_id: str
    # 事件版本号（同一语音段内单调递增）。
    revision: int
    # 文本负载（仅 PARTIAL / FINAL 事件使用）。
    text: str = ""
    # 置信度（mock 恒为 1.0）。
    confidence: float = 1.0
    # 边界事件对应的媒体时刻（毫秒），非边界事件为 None。
    at_ms: int | None = None
    # 识别轮次编号。
    generation: int = 1

    # 便捷属性：kind / type 统一返回事件类型（兼容不同调用风格）。
    @property
    def kind(self) -> AsrEventType:
        return self.event_type

    @property
    def type(self) -> AsrEventType:
        return self.event_type

    # 是否为最终结果事件。
    @property
    def is_final(self) -> bool:
        return self.event_type is AsrEventType.FINAL

    # 是否为中间结果事件。
    @property
    def is_partial(self) -> bool:
        return self.event_type is AsrEventType.PARTIAL

    # 若事件是语音边界，则返回对应的边界类型（开始/结束），否则返回 None。
    @property
    def speech_boundary(self) -> SpeechBoundaryType | None:
        if self.event_type is AsrEventType.SPEECH_START:
            return SpeechBoundaryType.SPEECH_START
        if self.event_type is AsrEventType.SPEECH_END:
            return SpeechBoundaryType.SPEECH_END
        return None


# 输入帧的类型变量：用于 _iterate 保持"任意输入类型"的泛型签名。
_FrameInput = TypeVar("_FrameInput")


# 单个识别流的运行期状态：cancelled 事件用于跨异步任务传播取消信号；
# consumed_frames 记录已成功消费的帧数（供故障注入计数使用）。
@dataclass(slots=True)
class _StreamState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    consumed_frames: int = 0


class ScriptedASR:
    """A deterministic pull-based ASR stream.

    The model emits one speech start for the stream, scripted partials as
    frames become available, and exactly one final plus one speech end when
    the source ends.  It accepts either an async iterable or a regular finite
    iterable, which is convenient for unit tests and future adapters.
    """

    # 构造：可注入自定义剧本（scenario）；delay_ms 为全局附加延迟（模拟
    # 网络/推理耗时）；max_active_streams 限制并发识别流数量，防止资源
    # 被无限占用。
    def __init__(
        self,
        scenario: AsrScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_streams: int = 128,
    ) -> None:
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_streams <= 0:
            raise ValueError("max_active_streams must be positive")
        self.scenario = scenario or AsrScenario()
        self.delay_ms = delay_ms
        # 活跃流注册表：stream_id -> 运行期状态。
        self._streams: dict[str, _StreamState] = {}
        self._max_active_streams = max_active_streams
        # 统计用：本实例累计产出的事件总数。
        self.emitted_events = 0

    # 取消一条流：置位取消事件。此后所有已排定/尚未排定的事件都会被抑制，
    # 已产出的中间结果不会"回滚"（流式语义下无法撤回）。
    async def cancel(self, stream_id: str) -> None:
        """Cancel a stream; subsequent and delayed events are suppressed."""

        state = self._streams.get(stream_id)
        if state is not None:
            state.cancelled.set()

    # close 是 cancel 的别名：统一"关闭即取消"的资源管理习惯。
    async def close(self, stream_id: str) -> None:
        await self.cancel(stream_id)

    # 识别入口：接受异步可迭代或普通可迭代的帧序列，返回一个可取消的
    # 异步迭代器。stream_id 用于标识流（取消/去重依赖它）；generation 为
    # 识别轮次；language 参数保留给未来的传输适配层（当前直接忽略）。
    def recognize(
        self,
        frames: AsyncIterable[AsrAudioFrame | bytes] | Iterable[AsrAudioFrame | bytes],
        *,
        stream_id: str = "asr-stream-1",
        generation: int = 1,
        language: str = "",
    ) -> AsyncIterator[AsrEvent]:
        """Return a cancellable async iterator for one recognition stream."""

        # 语言选择属于未来的传输适配层职责，此处显式丢弃以保持核心纯净。
        del language  # Language selection belongs to the future transport adapter.
        return self._recognize(frames, stream_id=stream_id, generation=generation)

    # Common adapter spelling used by callers that treat all model mocks as
    # streams.  Keeping this an alias avoids another implementation path.
    # （译文）这是调用方把"所有模型 mock 都视为流"时的通用拼写；
    # 保留该别名可以避免多实现一条代码路径。
    stream = recognize

    # 核心实现：一个异步生成器，按剧本依次产出边界/中间/最终事件。
    async def _recognize(
        self,
        frames: AsyncIterable[AsrAudioFrame | bytes] | Iterable[AsrAudioFrame | bytes],
        *,
        stream_id: str,
        generation: int,
    ) -> AsyncIterator[AsrEvent]:
        # ---- 前置校验：任何非法输入都立即拒绝，保证错误可预期 ----
        if not stream_id:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "stream_id must not be empty")
        if generation < 1:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        # 并发上限：活跃流达到上限且本次 stream_id 不在其中时拒绝。
        if len(self._streams) >= self._max_active_streams and stream_id not in self._streams:
            raise AvaStackError(ErrorCode.INTERNAL, "ASR mock active stream limit reached")
        # 同一 stream_id 不允许并发重复激活（保证取消/去重语义正确）。
        if stream_id in self._streams:
            raise AvaStackError(ErrorCode.INTERNAL, f"ASR stream {stream_id!r} is already active")

        # 注册本次识别流的状态，并初始化游标变量：
        # revision 随每个事件递增；partial_index 记录剧本中已吐出的中间结果
        # 下标；emitted_start 标记是否已发出 SPEECH_START（一个流只允许一次开始）。
        state = _StreamState()
        self._streams[stream_id] = state
        revision = 0
        partial_index = 0
        emitted_start = False
        try:
            async for raw_frame in self._iterate(frames):
                frame = self._coerce_frame(raw_frame, state.consumed_frames + 1)
                # 每个"消费点"都检查取消：一旦取消立即返回，不再产出任何事件。
                if state.cancelled.is_set():
                    return
                state.consumed_frames += 1
                # 故障注入检查：超过 error_after_frames 帧后抛错。检查时机
                # 固定在下一次事件产生之前，保证错误时序可复现。
                if self.scenario.error_after_frames is not None and (
                    state.consumed_frames > self.scenario.error_after_frames
                ):
                    raise AvaStackError(self.scenario.error_code, self.scenario.error_message)
                # 首个被消费的帧触发语音开始边界（带可配置的边界延迟）。
                if not emitted_start:
                    await self._delay(self.scenario.boundary_delay_ms)
                    if state.cancelled.is_set():
                        return
                    revision += 1
                    event = AsrEvent(
                        AsrEventType.SPEECH_START,
                        self.scenario.utterance_id,
                        revision,
                        at_ms=self.scenario.speech_start_ms,
                        generation=generation,
                    )
                    emitted_start = True
                    self.emitted_events += 1
                    yield event

                # A script can emit at most one partial per consumed frame;
                # remaining partials are flushed at stream end.
                # （译文）每个输入帧至多吐出一个中间结果（剧本驱动）；
                # 剩余的中间结果会在流结束时统一补发（见下方收尾逻辑）。
                if partial_index < len(self.scenario.partials):
                    await self._delay(self.scenario.partial_delay_ms)
                    if state.cancelled.is_set():
                        return
                    revision += 1
                    event = AsrEvent(
                        AsrEventType.PARTIAL,
                        self.scenario.utterance_id,
                        revision,
                        text=self.scenario.partials[partial_index],
                        generation=generation,
                    )
                    partial_index += 1
                    self.emitted_events += 1
                    yield event
                # 遇到 end_of_stream 标记帧：跳出循环进入收尾阶段。
                if frame.end_of_stream:
                    break

            if state.cancelled.is_set():
                return
            # 空流（没有任何帧被消费）不产出任何事件：没有语音就没有 FINAL，
            # 避免伪造一次"空转"识别（与 VAD 行为保持一致）。
            if not emitted_start:
                # An empty stream has no speech and therefore no final.  This
                # mirrors VAD behaviour and prevents a fake utterance.
                return
            # 收尾：补发剧本中尚未吐出的中间结果。
            while partial_index < len(self.scenario.partials):
                await self._delay(self.scenario.partial_delay_ms)
                if state.cancelled.is_set():
                    return
                revision += 1
                event = AsrEvent(
                    AsrEventType.PARTIAL,
                    self.scenario.utterance_id,
                    revision,
                    text=self.scenario.partials[partial_index],
                    generation=generation,
                )
                partial_index += 1
                self.emitted_events += 1
                yield event

            # 最终结果：恰好一个 FINAL，随后是语音结束边界。
            await self._delay(self.scenario.final_delay_ms)
            if state.cancelled.is_set():
                return
            revision += 1
            final_event = AsrEvent(
                AsrEventType.FINAL,
                self.scenario.utterance_id,
                revision,
                text=self.scenario.final,
                generation=generation,
            )
            self.emitted_events += 1
            yield final_event

            # 语音结束边界：标志该语音段结束。
            await self._delay(self.scenario.boundary_delay_ms)
            if state.cancelled.is_set():
                return
            revision += 1
            end_event = AsrEvent(
                AsrEventType.SPEECH_END,
                self.scenario.utterance_id,
                revision,
                at_ms=self.scenario.speech_end_ms,
                generation=generation,
            )
            self.emitted_events += 1
            yield end_event
        finally:
            # A generator closed by the consumer is cancellation, too.  The
            # state is removed only after the generator has no path left that
            # could publish a late event.
            # （译文）生成器被消费方提前关闭同样视为取消。只有在该生成器
            # 不存在任何"可能发布迟到事件"的路径后，才注销流状态。
            # 因此 finally 中统一置位取消事件并移除注册表项。
            state.cancelled.set()
            self._streams.pop(stream_id, None)

    # 统一延迟实现：全局延迟与剧本延迟叠加后异步睡眠。
    async def _delay(self, delay_ms: int) -> None:
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)

    # 输入归一化：把任意可迭代（异步或同步）统一转为异步迭代器。
    @staticmethod
    async def _iterate(
        frames: AsyncIterable[_FrameInput] | Iterable[_FrameInput],
    ) -> AsyncIterator[_FrameInput]:
        # 优先按异步迭代处理。
        if hasattr(frames, "__aiter__"):
            async for frame in frames:  # type: ignore[union-attr]
                yield frame
            return
        # 同步可迭代则逐项转交；每项之间主动让出控制权（sleep(0)），
        # 使取消信号有机会在帧与帧之间被观察到。
        for frame in frames:  # type: ignore[union-attr]
            yield frame
            # Yield control even for a synchronous test iterable so cancellation
            # has a chance to be observed between frames.
            await asyncio.sleep(0)

    # 帧强制转换与严格校验：把 bytes / 普通对象转换为 AsrAudioFrame，
    # 并校验序列号连续性、格式参数、时间戳连续性与 PCM 数据合法性。
    @staticmethod
    def _coerce_frame(raw: AsrAudioFrame | bytes, expected_sequence: int) -> AsrAudioFrame:
        # bytes / bytearray / memoryview 直接包装成帧（序列号由调用方指定）。
        if isinstance(raw, (bytes, bytearray, memoryview)):
            frame = AsrAudioFrame(bytes(raw), sequence=expected_sequence)
        else:
            frame = raw
        if not isinstance(frame, AsrAudioFrame):
            # Structural compatibility for a future adapter's plain frame
            # object, while retaining strict validation at this boundary.
            # （译文）为未来适配器的"普通帧对象"提供结构兼容，同时在此边界
            # 保留严格校验：按字段名逐个提取并转换。
            try:
                frame = AsrAudioFrame(
                    bytes(frame.pcm),
                    sequence=int(frame.sequence),
                    media_timestamp_samples=getattr(frame, "media_timestamp_samples", None),
                    sample_rate_hz=int(frame.sample_rate_hz),
                    channels=int(frame.channels),
                    frame_duration_ms=int(frame.frame_duration_ms),
                    encoding=str(frame.encoding),
                    end_of_stream=bool(getattr(frame, "end_of_stream", False)),
                )
            except (AttributeError, TypeError, ValueError) as exc:
                raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "invalid ASR audio frame") from exc
        # 序列号必须与期望值严格连续（不允许乱序/重复/跳号）。
        if frame.sequence != expected_sequence:
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                "ASR sequence must be contiguous: "
                f"expected {expected_sequence}, got {frame.sequence}",
            )
        # 格式强校验：采样率 / 声道 / 帧长 / 编码 / 帧字节数必须与本 mock
        # 唯一支持的格式完全一致。
        if (
            frame.sample_rate_hz != ASR_SAMPLE_RATE_HZ
            or frame.channels != ASR_CHANNELS
            or frame.frame_duration_ms != ASR_FRAME_DURATION_MS
            or frame.encoding.upper() != "PCM_S16LE"
            or len(frame.pcm) != ASR_BYTES_PER_FRAME
        ):
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                "ASR input must be 16 kHz mono PCM_S16LE with 20 ms frames",
            )
        # 时间戳连续性校验：若提供了媒体时间戳，则必须与期望值逐帧对齐。
        expected_timestamp = (expected_sequence - 1) * ASR_SAMPLES_PER_FRAME
        if (
            frame.media_timestamp_samples is not None
            and frame.media_timestamp_samples != expected_timestamp
        ):
            raise AvaStackError(
                ErrorCode.INVALID_ARGUMENT,
                "ASR media_timestamp_samples must be continuous",
            )
        # Force the bytes through struct once so malformed buffer-like input
        # cannot pass silently.  S16LE unpacking is deterministic and cheap.
        # （译文）把 PCM 字节强制过一次 struct 解包，使畸形 buffer 输入无法
        # 静默通过；S16LE 解包是确定且廉价的校验手段。
        try:
            struct.unpack("<320h", frame.pcm)
        except struct.error as exc:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "invalid PCM_S16LE frame") from exc
        return frame


# 兼容别名：为不同命名风格（大写缩略 ASR / 驼峰 Asr / 模型后缀 Model）的
# 调用方提供同一实现，避免为每个名字复制一份代码。
AsrFrame = AsrAudioFrame
AudioFrame = AsrAudioFrame
ScriptedAsr = ScriptedASR
ScriptedAsrModel = ScriptedASR
