"""LLM 服务核心：确定性的脚本化（Scripted）流式大语言模型 mock。

本模块仅用标准库实现，行为完全可预测：
  - 输入为 GenerateRequest（generation_id + 消息 + 采样参数）；
  - 输出为"拉取式"异步事件流：若干个 DELTA（文本增量）-> 可选 USAGE
    （token 统计）-> 恰好一个 FINISH（结束标记）；
  - LlmScenario 控制增量脚本、时间间隔与故障注入；
  - 支持按 generation_id 取消正在进行的生成（取消后不再产出任何事件）。
"""

from __future__ import annotations

import asyncio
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


# LLM 输出事件的类型枚举（StrEnum）：DELTA（文本增量）-> USAGE（用量统计）
# -> FINISH（结束）。由 ScriptedLLM 保证事件顺序。
class LlmEventType(StrEnum):
    DELTA = "LLM_DELTA"
    USAGE = "USAGE"
    FINISH = "LLM_DONE"


# ---------------------------------------------------------------------------
# GenerateRequest：纯 LLM mock 消费的最小请求对象。
# frozen + slots 保证请求不可变、内存紧凑，便于并发与缓存。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class GenerateRequest:
    """Minimal request object consumed by the pure LLM mock."""

    # 本次生成任务的唯一标识（取消 / 去重 / 日志都依赖它）。
    generation_id: str
    # 对话消息序列（本轮 mock 不解析其内容，仅透传以模拟真实调用形状）。
    messages: tuple[object, ...] = ()
    # 模型分组名（模拟路由到不同模型，mock 中仅作记录）。
    model_group: str = "test"
    # 最大输出长度（字符级上限，见 _generate 中的截断逻辑）。
    max_tokens: int = 0
    # 采样温度：0 表示贪心（确定性），mock 中不实际影响输出。
    temperature: float = 0.0
    # 生成轮次编号（从 1 开始，用于区分重试 / 多轮生成）。
    generation: int = 1

    # 便捷构造方法：把纯文本包装成一条消息，便于冒烟测试快速发起请求。
    @classmethod
    def from_text(cls, generation_id: str, text: str, **kwargs: object) -> GenerateRequest:
        return cls(generation_id=generation_id, messages=(text,), **kwargs)


# ---------------------------------------------------------------------------
# LlmScenario：一次脚本化生成的"剧本"与故障控制参数。
# 所有字段都有确定性默认值，覆盖后可注入延迟、截断与故障。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LlmScenario:
    # 文本增量脚本：按顺序逐条吐出，默认三条合起来是一句完整问候。
    deltas: tuple[str, ...] = ("你", "好，", "很高兴见到你。")
    # 相邻增量之间的间隔（毫秒），模拟推理逐 token 产出的节奏。
    interval_ms: int = 0
    # 首个增量之前的额外延迟（毫秒），模拟首 token 延迟（TTFT）。
    first_delta_delay_ms: int = 0
    # FINISH 事件的结束原因（对应 OpenAI 风格的 finish_reason）。
    finish_reason: str = "stop"
    # 是否在 FINISH 之前额外产出一条 USAGE（用量统计）事件。
    include_usage: bool = False
    # 故障注入：产出这么多条增量之后抛错；None 表示不注入。
    error_after_deltas: int | None = None
    # 注入错误的描述信息与错误码。
    error_message: str = "scripted LLM failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    # 构造后校验：所有延迟 / 计数字段必须非负，否则立即拒绝。
    def __post_init__(self) -> None:
        if self.interval_ms < 0 or self.first_delta_delay_ms < 0:
            raise ValueError("LLM delays must be non-negative")
        if self.error_after_deltas is not None and self.error_after_deltas < 0:
            raise ValueError("error_after_deltas must be non-negative")


# ---------------------------------------------------------------------------
# Usage / Finish：事件负载结构。
# Usage 描述一次生成的 token 统计；Finish 描述生成结束的原因。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Usage:
    # 输入（提示）token 数。
    prompt_tokens: int
    # 输出（补全）token 数。
    completion_tokens: int
    # 合计 token 数。
    total_tokens: int


@dataclass(frozen=True, slots=True)
class Finish:
    # 结束原因（如 "stop" / "length"）。
    reason: str = "stop"


# ---------------------------------------------------------------------------
# LlmEvent：一次生成过程中产出的单个事件。
# 同一时刻只有一个负载字段被填充（text_delta / usage / finish 三选一），
# 通过 event_type 区分；sequence 为事件序号（单调递增）。
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LlmEvent:
    """One generated event; only one payload field is populated."""

    # 事件类型：增量 / 用量 / 结束。
    event_type: LlmEventType
    # 所属生成任务的标识。
    generation_id: str
    # 事件序号（同一生成内单调递增）。
    sequence: int
    # DELTA 负载：本次新增的文本片段。
    text_delta: str = ""
    # USAGE 负载：token 统计（仅 USAGE 事件填充）。
    usage: Usage | None = None
    # FINISH 负载：结束原因（仅 FINISH 事件填充）。
    finish: Finish | None = None
    # 生成轮次编号。
    generation: int = 1

    # 便捷属性：kind / type 统一返回事件类型（兼容不同调用风格）。
    @property
    def kind(self) -> LlmEventType:
        return self.event_type

    @property
    def type(self) -> LlmEventType:
        return self.event_type

    # 是否为文本增量事件。
    @property
    def is_delta(self) -> bool:
        return self.event_type is LlmEventType.DELTA

    # 是否为结束事件。
    @property
    def is_finish(self) -> bool:
        return self.event_type is LlmEventType.FINISH

    # 是否"最终事件"：本 mock 中 FINISH 即最终事件（别名语义）。
    @property
    def is_final(self) -> bool:
        return self.is_finish


# 单个生成任务的运行期状态：cancelled 事件用于跨异步任务传播取消信号。
@dataclass(slots=True)
class _GenerationState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


class ScriptedLLM:
    """Deterministic streaming LLM mock with generation cancellation."""

    # 构造：可注入自定义剧本（scenario）；delay_ms 为全局附加延迟（模拟
    # 网络/推理耗时）；max_active_generations 限制并发生成数。
    def __init__(
        self,
        scenario: LlmScenario | None = None,
        *,
        delay_ms: int = 0,
        max_active_generations: int = 128,
    ) -> None:
        if delay_ms < 0:
            raise ValueError("delay_ms must be non-negative")
        if max_active_generations <= 0:
            raise ValueError("max_active_generations must be positive")
        self.scenario = scenario or LlmScenario()
        self.delay_ms = delay_ms
        # 活跃生成注册表：generation_id -> 运行期状态。
        self._generations: dict[str, _GenerationState] = {}
        self._max_active_generations = max_active_generations
        # 统计用：本实例累计产出的事件总数。
        self.emitted_events = 0

    # 取消一次生成：置位取消事件。此后所有已排定/未排定的事件都会被抑制，
    # 已产出的增量不会"回滚"（流式语义下无法撤回）。
    async def cancel(self, generation_id: str) -> None:
        state = self._generations.get(generation_id)
        if state is not None:
            state.cancelled.set()

    # close 是 cancel 的别名：统一"关闭即取消"的资源管理习惯。
    async def close(self, generation_id: str) -> None:
        await self.cancel(generation_id)

    # 生成入口：接受 GenerateRequest 或字符串（字符串被当作 generation_id
    # 的简写，供适配层冒烟测试使用）；传入对象时也可用可选参数覆盖字段。
    def generate(
        self,
        request: GenerateRequest | str,
        *,
        generation_id: str | None = None,
        generation: int | None = None,
        messages: tuple[object, ...] | None = None,
        model_group: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ):
        """Return an async generator for one generation.

        A string is accepted as a shorthand generation id for adapter smoke
        tests.  Structured callers should pass :class:`GenerateRequest`.
        """

        # 字符串简写：用可选参数补齐 GenerateRequest 的其余字段。
        if isinstance(request, str):
            request = GenerateRequest(
                generation_id=generation_id or request,
                messages=() if messages is None else messages,
                model_group="test" if model_group is None else model_group,
                max_tokens=0 if max_tokens is None else max_tokens,
                temperature=0.0 if temperature is None else temperature,
                generation=1 if generation is None else generation,
            )
        # 若传入 GenerateRequest 且同时给出任意覆盖参数，则以"未覆盖字段
        # 沿用原值"的方式重建请求（frozen 对象不可原地修改）。
        elif any(
            value is not None
            for value in (generation_id, generation, messages, model_group, max_tokens, temperature)
        ):
            request = GenerateRequest(
                generation_id=generation_id or request.generation_id,
                messages=request.messages if messages is None else messages,
                model_group=request.model_group if model_group is None else model_group,
                max_tokens=request.max_tokens if max_tokens is None else max_tokens,
                temperature=request.temperature if temperature is None else temperature,
                generation=request.generation if generation is None else generation,
            )
        return self._generate(request)

    # stream 是 generate 的别名：所有模型 mock 统一以"流"的形式对外暴露。
    stream = generate

    # 核心实现：一个异步生成器，产出 DELTA/USAGE/FINISH 事件序列。
    async def _generate(self, request: GenerateRequest):
        # ---- 前置校验：任何非法输入都立即拒绝，保证错误可预期 ----
        if not request.generation_id:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "generation_id must not be empty")
        if request.generation < 1:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if request.max_tokens < 0:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "max_tokens must be non-negative")
        if not 0.0 <= request.temperature <= 2.0:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "temperature must be between 0 and 2")
        # 并发上限：活跃生成达到上限且本次 generation_id 不在其中时拒绝。
        if (
            len(self._generations) >= self._max_active_generations
            and request.generation_id not in self._generations
        ):
            raise AvaStackError(ErrorCode.INTERNAL, "LLM mock active generation limit reached")
        # 同一 generation_id 不允许并发重复激活（保证取消 / 去重语义正确）。
        if request.generation_id in self._generations:
            raise AvaStackError(
                ErrorCode.INTERNAL,
                f"LLM generation {request.generation_id!r} is already active",
            )

        # 注册生成状态并初始化游标：sequence 为事件序号，
        # emitted_deltas 为已产出增量数（供故障注入计数）。
        state = _GenerationState()
        self._generations[request.generation_id] = state
        sequence = 0
        emitted_deltas = 0
        deltas = self.scenario.deltas
        # max_tokens 作为"字符级"上限对增量脚本做截断（非真实 tokenizer）：
        # 从每条增量中截取剩余额度，保证输出长度确定且可预测。
        if request.max_tokens:
            # The scripted tokens are deltas rather than tokenizer output.  A
            # character limit is deterministic and avoids importing a runtime
            # tokenizer into the mock.
            remaining = request.max_tokens
            limited: list[str] = []
            for delta in deltas:
                if remaining <= 0:
                    break
                value = delta[:remaining]
                if value:
                    limited.append(value)
                    remaining -= len(value)
            deltas = tuple(limited)
        try:
            # 首增量前的延迟（模拟首 token 延迟），期间可被取消。
            await self._delay(self.scenario.first_delta_delay_ms)
            if state.cancelled.is_set():
                return
            # 逐条产出增量：故障注入检查放在产出之前，保证错误时序确定。
            for index, delta in enumerate(deltas):
                if (
                    self.scenario.error_after_deltas is not None
                    and emitted_deltas >= self.scenario.error_after_deltas
                ):
                    raise AvaStackError(self.scenario.error_code, self.scenario.error_message)
                # 第一条增量之前不等待间隔，之后每条之间等待 interval_ms。
                if index:
                    await self._delay(self.scenario.interval_ms)
                # 每个产出点都检查取消：取消后立即结束，不产出任何事件。
                if state.cancelled.is_set():
                    return
                sequence += 1
                emitted_deltas += 1
                self.emitted_events += 1
                yield LlmEvent(
                    LlmEventType.DELTA,
                    request.generation_id,
                    sequence,
                    text_delta=delta,
                    generation=request.generation,
                )

            # 可选：USAGE 事件。mock 中没有真实 tokenizer，故 completion_tokens
            # 用"增量字符总数"近似，prompt_tokens 记 0。
            if self.scenario.include_usage:
                if state.cancelled.is_set():
                    return
                sequence += 1
                self.emitted_events += 1
                completion_tokens = sum(len(delta) for delta in deltas)
                usage = Usage(0, completion_tokens, completion_tokens)
                yield LlmEvent(
                    LlmEventType.USAGE,
                    request.generation_id,
                    sequence,
                    usage=usage,
                    generation=request.generation,
                )

            # 最后：恰好一个 FINISH 事件，携带结束原因。
            if state.cancelled.is_set():
                return
            sequence += 1
            self.emitted_events += 1
            yield LlmEvent(
                LlmEventType.FINISH,
                request.generation_id,
                sequence,
                finish=Finish(self.scenario.finish_reason),
                generation=request.generation,
            )
        finally:
            # 无论正常结束、抛错还是生成器被关闭，都置位取消并注销状态，
            # 防止迟到事件被发布（生成器关闭即视为取消）。
            state.cancelled.set()
            self._generations.pop(request.generation_id, None)

    # 统一延迟实现：全局延迟与剧本延迟叠加后异步睡眠。
    async def _delay(self, delay_ms: int) -> None:
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)


# 兼容别名：为不同命名风格（LLM / Llm / LlmModel）提供同一实现。
ScriptedLlm = ScriptedLLM
ScriptedLlmModel = ScriptedLLM
