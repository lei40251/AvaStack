"""不可变 PipelineSpec：Session 的业务组合契约（对应 FR-032、FR-003）。

一个 Session 在创建时必须显式提交且随后冻结一组四个模式字段：
- input_mode：输入来源（实时音频 / 文本 / 外部音频）；
- conversation_mode：对话方式（绕过 LLM 直驱 / 走 LLM 对话）；
- speech_output_mode：语音输出（原声透传 / 变声 / TTS）；
- motion_mode：动作策略（手工 / 音频反应 / 文本语义 / 混合）。

组合必须在创建时通过 ALLOWED_CORE_COMBINATIONS 白名单校验
（首版只允许五类基础组合，见 08-service-contracts.md），
再按最小资源路径申请模型租约；驱动源在 Session 存续期间不可切换或混合
（09-state-errors.md ST-SES-009、03-scheduling-bindings.md）。
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import AvaStackError, ErrorCode


class InputMode(StrEnum):
    """输入来源模式。

    LIVE_AUDIO：浏览器上行实时音频（原声直驱/对话的语音输入）；
    TEXT：文本驱动（无上行音轨，从 Gateway 进入 Orchestrator）；
    EXTERNAL_AUDIO：外部音频入口（规格 17 电话桥接启用后可用）。
    """

    LIVE_AUDIO = "LIVE_AUDIO"
    TEXT = "TEXT"
    EXTERNAL_AUDIO = "EXTERNAL_AUDIO"


class ConversationMode(StrEnum):
    """对话方式：BYPASS 绕过 LLM 直接驱动；LLM_CHAT 走 LLM 多轮对话。"""

    BYPASS = "BYPASS"
    LLM_CHAT = "LLM_CHAT"


class SpeechOutputMode(StrEnum):
    """语音输出模式：PASSTHROUGH 原声透传；VOICE_CONVERSION 变声；
    TTS 文本转语音（由 Orchestrator 送入合成 PCM）。"""

    PASSTHROUGH = "PASSTHROUGH"
    VOICE_CONVERSION = "VOICE_CONVERSION"
    TTS = "TTS"


class MotionMode(StrEnum):
    """动作策略：MANUAL 仅显式接口动作；AUDIO_REACTIVE 音频反应动作；
    TEXT_SEMANTIC 文本语义动作；HYBRID 同时启用音频反应与文本语义。"""

    MANUAL = "MANUAL"
    AUDIO_REACTIVE = "AUDIO_REACTIVE"
    TEXT_SEMANTIC = "TEXT_SEMANTIC"
    HYBRID = "HYBRID"


# 首版允许的五类基础组合白名单（输入, 对话, 语音输出）。
# 表外组合在分配 GPU/模型资源之前就被拒绝（TEST-CT-020）；
# 若未来启用 EXTERNAL_AUDIO，可把对应 LIVE_AUDIO 位置替换为 EXTERNAL_AUDIO。
ALLOWED_CORE_COMBINATIONS = {
    (InputMode.LIVE_AUDIO, ConversationMode.BYPASS, SpeechOutputMode.PASSTHROUGH),
    (InputMode.LIVE_AUDIO, ConversationMode.BYPASS, SpeechOutputMode.VOICE_CONVERSION),
    (InputMode.LIVE_AUDIO, ConversationMode.LLM_CHAT, SpeechOutputMode.TTS),
    (InputMode.TEXT, ConversationMode.BYPASS, SpeechOutputMode.TTS),
    (InputMode.TEXT, ConversationMode.LLM_CHAT, SpeechOutputMode.TTS),
}


class PipelineSpec(BaseModel):
    """Session 的不可变业务组合（创建后冻结，禁止修改）。

    - extra="forbid" + frozen=True：拒绝未知字段且不可变，
      任何更新请求都不得修改已提交的组合（ST-SES-009）；
    - voice_id / voice_conversion_profile_id：TTS / 变声所需的模型标识，
      分别由语音输出模式决定是否必填。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_mode: InputMode
    conversation_mode: ConversationMode
    speech_output_mode: SpeechOutputMode
    motion_mode: MotionMode
    voice_id: str | None = Field(default=None, max_length=128)
    voice_conversion_profile_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_combination(self) -> PipelineSpec:
        # 1) 核心三元组必须在 v1 白名单内（表外组合直接拒绝）。
        combination = (self.input_mode, self.conversation_mode, self.speech_output_mode)
        if combination not in ALLOWED_CORE_COMBINATIONS:
            raise ValueError("input/conversation/speech-output combination is not in the v1 table")
        # 2) TTS 必须指定 voice_id；变声必须指定变声 Profile。
        if self.speech_output_mode is SpeechOutputMode.TTS and not self.voice_id:
            raise ValueError("voice_id is required for TTS")
        if (
            self.speech_output_mode is SpeechOutputMode.VOICE_CONVERSION
            and not self.voice_conversion_profile_id
        ):
            raise ValueError("voice_conversion_profile_id is required for VOICE_CONVERSION")
        # 3) 文本语义/混合动作必须存在文本来源（TEXT 输入或 LLM 对话），
        #    否则动作引擎无文本可解析，属于配置错误而非能力缺失。
        if self.motion_mode in {MotionMode.TEXT_SEMANTIC, MotionMode.HYBRID}:
            has_text = (
                self.input_mode is InputMode.TEXT
                or self.conversation_mode is ConversationMode.LLM_CHAT
            )
            if not has_text:
                raise ValueError("TEXT_SEMANTIC/HYBRID requires a text source")
        return self

    @property
    def has_turns(self) -> bool:
        """是否存在 Turn 语义（文本输入或 LLM 对话）。

        决定 Orchestrator 是否需要创建 Turn/排队 TTS 输出，
        以及 INTERRUPT 控制是否合法（见 assert_interrupt_supported）。
        """
        return (
            self.input_mode is InputMode.TEXT or self.conversation_mode is ConversationMode.LLM_CHAT
        )

    @property
    def required_session_resources(self) -> tuple[str, ...]:
        """所有组合都持有的 SESSION 级绑定：Orchestrator 与 Avatar。

        模型级短租约（ASR/LLM/TTS/变声 STREAM 或 TASK）不在此列，
        由各组合在需要时才申请（03-scheduling-bindings.md）。
        """
        return ("ORCHESTRATOR", "AVATAR")

    def assert_interrupt_supported(self) -> None:
        """校验当前组合是否支持 INTERRUPT 控制动作。

        仅文本/对话型组合（has_turns）才有可中断的 Turn 或排队输出；
        原声/变声直驱管道不支持打断，应返回 FAILED_PRECONDITION（FR-008）。
        """
        if not self.has_turns:
            raise AvaStackError(
                ErrorCode.FAILED_PRECONDITION,
                "INTERRUPT is not valid for a direct-drive pipeline",
            )
