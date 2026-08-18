from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum

from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.pipeline import PipelineSpec, SpeechOutputMode


# ---------------------------------------------------------------------------
# 测试用 Avatar 引擎核心：会话生命周期、音频驱动与动作仲裁的状态机。
# ---------------------------------------------------------------------------
# 设计要点（与架构规则对齐）：
#   * Avatar 拥有媒体传输，并强制"同一时刻只有一个音频源"：
#     音频来源必须与 PipelineSpec.speech_output_mode 一一对应；
#   * 代际（generation）语义：打断（interrupt）推进代际并清零序列，
#     旧代际的音频帧会被直接忽略，保证打断后旧流不生效；
#   * 动作仲裁：同通道内高优先级动作可抢占低优先级动作，已受理动作幂等；
#   * 会话创建幂等：同 ID 且管线一致时复用已有会话。
# ---------------------------------------------------------------------------
class ActionSourcePriority(IntEnum):
    """动作来源优先级（数值越大越优先）。

    IDLE(10) < AUDIO(20) < TEXT(30) < API(40) < SYSTEM(50)：
    低优先级动作无法抢占同通道正在执行的高优先级动作。
    """
    IDLE = 10
    AUDIO = 20
    TEXT = 30
    API = 40
    SYSTEM = 50


class ActionStatus(StrEnum):
    """动作生命周期状态：ACCEPTED（已受理）/ REJECTED（被拒绝）/ COMPLETED（已完成）。"""
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True, slots=True)
class AvatarAction:
    """一条数字人动作指令（不可变）。

    ``action_id`` 唯一标识该动作；``channel`` 为动作通道（如 gesture /
    expression / gaze / posture）；
    ``name`` 为通道内的动作名（如 wave / smile）；``source`` 为动作来源（如 TTS / AUDIO / API）；
    ``priority`` 为优先级（见 ActionSourcePriority）；
    ``start_at_media_timestamp_samples`` 为期望开始的媒体时间戳（采样点）；
    ``duration_ms`` 为动作持续时长（毫秒）。
    """
    action_id: str
    channel: str
    name: str
    source: str
    priority: int
    start_at_media_timestamp_samples: int = 0
    duration_ms: int = 300


@dataclass(slots=True)
class AvatarSession:
    """单个 Avatar 会话的运行时状态（可变）。

    ``pipeline`` 为会话绑定的不可变管线规格（PipelineSpec）；
    ``generation`` 为当前代际——打断时递增，用于废弃旧代际的音频；
    ``last_audio_sequence`` 为最近一次被受理的音频帧序号（用于连续性校验）；
    ``audio_source`` 记录当前音频的来源（音频源互斥的判定依据）；
    ``actions`` / ``channel_actions`` 记录动作状态与每个通道的当前动作；
    ``lock`` 保护该会话的并发修改。
    """
    session_id: str
    pipeline: PipelineSpec
    generation: int = 1
    last_audio_sequence: int = 0
    audio_source: str | None = None
    actions: dict[str, ActionStatus] = field(default_factory=dict)
    channel_actions: dict[str, AvatarAction] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class TestAvatarEngine:
    """测试用 Avatar 引擎：无模型推理，仅提供确定性的能力声明与帧标记。

    ``capabilities`` 声明引擎支持的能力集合；``frame_marker`` 为每一帧音频
    生成确定性标记，供上层（测试 / 断言 / 日志）唯一标识一帧被引擎受理。
    """
    capabilities = frozenset(
        {"lip_sync", "gesture", "expression", "gaze", "posture", "audio_reactive", "text_semantic"}
    )

    def frame_marker(self, *, source: str, sequence: int, generation: int) -> str:
        return f"test-avatar:{source}:seq={sequence}:gen={generation}"


class AvatarState:
    """会话级 Avatar 状态机：会话生命周期、音频驱动、动作仲裁与打断。

    设计要点：
      * 会话创建是幂等的：同 ID 且管线一致时复用已有会话；
      * 音频驱动强制"单音频源"：来源必须与 PipelineSpec 的 speech_output_mode
        匹配，任何时刻只有一个来源可推进序列；
      * 代际（generation）语义：打断推进代际并清零序列，旧代际音频帧被
        直接忽略，保证"打断后旧流不生效"；
      * 动作仲裁：同通道高优先级动作可抢占低优先级，已受理动作幂等。
    """
    # 测试引擎支持的动作表：通道 -> 允许的动作名集合。
    SUPPORTED_ACTIONS = {
        "gesture": frozenset({"wave"}),
        "expression": frozenset({"smile", "neutral"}),
        "gaze": frozenset({"camera"}),
        "posture": frozenset({"upright"}),
    }

    def __init__(self, engine: TestAvatarEngine | None = None) -> None:
        """构造状态机：可注入自定义引擎（便于测试），缺省用默认测试引擎。"""
        self.engine = engine or TestAvatarEngine()
        self._sessions: dict[str, AvatarSession] = {}
        self._lock = asyncio.Lock()

    async def create(self, session_id: str, pipeline: PipelineSpec) -> AvatarSession:
        """创建（或复用）会话。

        幂等语义：同 ID 且管线完全一致时返回已有会话；ID 相同但管线不同则
        抛出 ALREADY_EXISTS，避免静默覆盖正在运行的会话配置。
        """
        async with self._lock:
            existing = self._sessions.get(session_id)
            if existing:
                if existing.pipeline != pipeline:
                    raise AvaStackError(ErrorCode.ALREADY_EXISTS, "Avatar Session Pipeline differs")
                return existing
            session = AvatarSession(session_id=session_id, pipeline=pipeline)
            self._sessions[session_id] = session
            return session

    async def get(self, session_id: str) -> AvatarSession:
        """按 ID 取会话；不存在时抛出 NOT_FOUND。"""
        return self._require(session_id)

    async def drive_audio(
        self,
        session_id: str,
        *,
        source: str,
        generation: int,
        sequence: int,
        pcm: bytes,
    ) -> str | None:
        """受理一帧"驱动音频"，返回引擎标记；帧被忽略时返回 None。

        该方法是音频源互斥的核心：
          * 来源必须与 PipelineSpec.speech_output_mode 映射一致
            （PASSTHROUGH -> PASSTHROUGH、VOICE_CONVERSION -> VOICE_CONVERSION、
            TTS -> TTS），否则视为管线违规；
          * 代际小于当前代际的旧帧直接忽略（返回 None）；
          * 代际推进时重置序列计数；序列必须严格连续（+1）；
          * PCM 载荷不能为空。
        全部校验通过后记录当前音频来源与序列，并返回确定性标记。
        """
        session = self._require(session_id)
        # 把管线输出模式映射为唯一的音频来源名（单音频源约束的判定依据）。
        expected = {
            SpeechOutputMode.PASSTHROUGH: "PASSTHROUGH",
            SpeechOutputMode.VOICE_CONVERSION: "VOICE_CONVERSION",
            SpeechOutputMode.TTS: "TTS",
        }[session.pipeline.speech_output_mode]
        # 来源与管线不符：拒绝该帧（音频源互斥的第一道闸）。
        if source != expected:
            raise AvaStackError(
                ErrorCode.FAILED_PRECONDITION, "audio driver source violates PipelineSpec"
            )
        # 旧代际帧：静默忽略（打断后旧流不再生效）。
        if generation < session.generation:
            return None
        # 加会话锁后做状态变更，避免并发推进序列。
        async with session.lock:
            if generation > session.generation:
                # 新代际：推进代际并重置序列，使新流从 1 开始。
                session.generation = generation
                session.last_audio_sequence = 0
            # 序列必须连续（+1）；乱序 / 重放均拒绝。
            if sequence != session.last_audio_sequence + 1:
                raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "audio sequence is not contiguous")
            # 空载荷拒绝。
            if not pcm:
                raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "PCM payload is empty")
            # 记录当前音频来源与序列，并返回确定性帧标记。
            session.audio_source = source
            session.last_audio_sequence = sequence
            return self.engine.frame_marker(source=source, sequence=sequence, generation=generation)

    async def interrupt(self, session_id: str, generation: int) -> None:
        """打断会话：把代际推进到 generation 并清零音频序列。

        仅当目标代际大于当前代际时才生效（幂等）；之后的旧代际音频帧
        会被 drive_audio 忽略，从而让"打断后新音频立即生效"。
        """
        session = self._require(session_id)
        async with session.lock:
            # 目标代际不高于当前代际：打断无效（幂等）。
            if generation <= session.generation:
                return
            session.generation = generation
            session.last_audio_sequence = 0

    async def submit_action(self, session_id: str, action: AvatarAction) -> ActionStatus:
        """提交一条动作指令，返回受理结果。

        仲裁规则：
          * 同一 action_id 重复提交：返回既有状态（幂等）；
          * 通道 / 动作名不在支持表内：抛出 UNSUPPORTED_ACTION；
          * 同通道已有更高优先级动作：拒绝（REJECTED）当前动作；
          * 否则受理（ACCEPTED）并记为该通道的当前动作。
        """
        session = self._require(session_id)
        async with session.lock:
            # 幂等：同一动作 ID 已存在时直接返回其既有状态。
            existing = session.actions.get(action.action_id)
            if existing:
                return existing
            # 校验通道与动作名是否受引擎支持。
            supported = self.SUPPORTED_ACTIONS.get(action.channel)
            if supported is None or action.name not in supported:
                raise AvaStackError(
                    ErrorCode.UNSUPPORTED_ACTION,
                    f"action {action.channel}/{action.name} is not supported by the test engine",
                )
            # 优先级仲裁：同通道当前动作优先级更高时拒绝（严格更低才拒绝）。
            current = session.channel_actions.get(action.channel)
            if current and action.priority < current.priority:
                session.actions[action.action_id] = ActionStatus.REJECTED
                return ActionStatus.REJECTED
            # 受理：记为该通道的当前动作并标记 ACCEPTED。
            session.channel_actions[action.channel] = action
            session.actions[action.action_id] = ActionStatus.ACCEPTED
            return ActionStatus.ACCEPTED

    async def complete_action(self, session_id: str, action_id: str) -> ActionStatus:
        """把处于 ACCEPTED 的动作标记为 COMPLETED；其它状态原样返回。"""
        session = self._require(session_id)
        async with session.lock:
            current = session.actions.get(action_id)
            if current is None:
                raise AvaStackError(ErrorCode.NOT_FOUND, "Avatar action not found")
            if current is ActionStatus.ACCEPTED:
                session.actions[action_id] = ActionStatus.COMPLETED
                return ActionStatus.COMPLETED
            return current

    async def close(self, session_id: str) -> bool:
        """关闭会话并移除其状态；会话不存在时返回 False。"""
        async with self._lock:
            return self._sessions.pop(session_id, None) is not None

    def _require(self, session_id: str) -> AvatarSession:
        """内部工具：取会话，不存在时抛出 NOT_FOUND。"""
        session = self._sessions.get(session_id)
        if session is None:
            raise AvaStackError(ErrorCode.NOT_FOUND, "Avatar Session not found")
        return session
