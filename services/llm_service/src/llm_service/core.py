from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum

try:
    from xavatar_common.errors import ErrorCode, XAvatarError
except ImportError:  # pragma: no cover - isolated package smoke tests only

    class ErrorCode(StrEnum):
        INVALID_ARGUMENT = "INVALID_ARGUMENT"
        INTERNAL = "INTERNAL"

    class XAvatarError(Exception):
        def __init__(self, code: ErrorCode, message: str, **_: object) -> None:
            super().__init__(message)
            self.code = code
            self.message = message


class LlmEventType(StrEnum):
    DELTA = "LLM_DELTA"
    USAGE = "USAGE"
    FINISH = "LLM_DONE"


@dataclass(frozen=True, slots=True)
class GenerateRequest:
    """Minimal request object consumed by the pure LLM mock."""

    generation_id: str
    messages: tuple[object, ...] = ()
    model_group: str = "test"
    max_tokens: int = 0
    temperature: float = 0.0
    generation: int = 1

    @classmethod
    def from_text(cls, generation_id: str, text: str, **kwargs: object) -> GenerateRequest:
        return cls(generation_id=generation_id, messages=(text,), **kwargs)


@dataclass(frozen=True, slots=True)
class LlmScenario:
    deltas: tuple[str, ...] = ("你", "好，", "很高兴见到你。")
    interval_ms: int = 0
    first_delta_delay_ms: int = 0
    finish_reason: str = "stop"
    include_usage: bool = False
    error_after_deltas: int | None = None
    error_message: str = "scripted LLM failure"
    error_code: ErrorCode = ErrorCode.INTERNAL

    def __post_init__(self) -> None:
        if self.interval_ms < 0 or self.first_delta_delay_ms < 0:
            raise ValueError("LLM delays must be non-negative")
        if self.error_after_deltas is not None and self.error_after_deltas < 0:
            raise ValueError("error_after_deltas must be non-negative")


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass(frozen=True, slots=True)
class Finish:
    reason: str = "stop"


@dataclass(frozen=True, slots=True)
class LlmEvent:
    """One generated event; only one payload field is populated."""

    event_type: LlmEventType
    generation_id: str
    sequence: int
    text_delta: str = ""
    usage: Usage | None = None
    finish: Finish | None = None
    generation: int = 1

    @property
    def kind(self) -> LlmEventType:
        return self.event_type

    @property
    def type(self) -> LlmEventType:
        return self.event_type

    @property
    def is_delta(self) -> bool:
        return self.event_type is LlmEventType.DELTA

    @property
    def is_finish(self) -> bool:
        return self.event_type is LlmEventType.FINISH

    @property
    def is_final(self) -> bool:
        return self.is_finish


@dataclass(slots=True)
class _GenerationState:
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)


class ScriptedLLM:
    """Deterministic streaming LLM mock with generation cancellation."""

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
        self._generations: dict[str, _GenerationState] = {}
        self._max_active_generations = max_active_generations
        self.emitted_events = 0

    async def cancel(self, generation_id: str) -> None:
        state = self._generations.get(generation_id)
        if state is not None:
            state.cancelled.set()

    async def close(self, generation_id: str) -> None:
        await self.cancel(generation_id)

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

        if isinstance(request, str):
            request = GenerateRequest(
                generation_id=generation_id or request,
                messages=() if messages is None else messages,
                model_group="test" if model_group is None else model_group,
                max_tokens=0 if max_tokens is None else max_tokens,
                temperature=0.0 if temperature is None else temperature,
                generation=1 if generation is None else generation,
            )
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

    stream = generate

    async def _generate(self, request: GenerateRequest):
        if not request.generation_id:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "generation_id must not be empty")
        if request.generation < 1:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "generation must start at 1")
        if request.max_tokens < 0:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "max_tokens must be non-negative")
        if not 0.0 <= request.temperature <= 2.0:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "temperature must be between 0 and 2")
        if (
            len(self._generations) >= self._max_active_generations
            and request.generation_id not in self._generations
        ):
            raise XAvatarError(ErrorCode.INTERNAL, "LLM mock active generation limit reached")
        if request.generation_id in self._generations:
            raise XAvatarError(
                ErrorCode.INTERNAL,
                f"LLM generation {request.generation_id!r} is already active",
            )

        state = _GenerationState()
        self._generations[request.generation_id] = state
        sequence = 0
        emitted_deltas = 0
        deltas = self.scenario.deltas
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
            await self._delay(self.scenario.first_delta_delay_ms)
            if state.cancelled.is_set():
                return
            for index, delta in enumerate(deltas):
                if (
                    self.scenario.error_after_deltas is not None
                    and emitted_deltas >= self.scenario.error_after_deltas
                ):
                    raise XAvatarError(self.scenario.error_code, self.scenario.error_message)
                if index:
                    await self._delay(self.scenario.interval_ms)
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
            state.cancelled.set()
            self._generations.pop(request.generation_id, None)

    async def _delay(self, delay_ms: int) -> None:
        total_ms = self.delay_ms + delay_ms
        if total_ms:
            await asyncio.sleep(total_ms / 1000)


ScriptedLlm = ScriptedLLM
ScriptedLlmModel = ScriptedLLM
