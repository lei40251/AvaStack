from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import ErrorCode, XAvatarError


class InputMode(StrEnum):
    LIVE_AUDIO = "LIVE_AUDIO"
    TEXT = "TEXT"
    EXTERNAL_AUDIO = "EXTERNAL_AUDIO"


class ConversationMode(StrEnum):
    BYPASS = "BYPASS"
    LLM_CHAT = "LLM_CHAT"


class SpeechOutputMode(StrEnum):
    PASSTHROUGH = "PASSTHROUGH"
    VOICE_CONVERSION = "VOICE_CONVERSION"
    TTS = "TTS"


class MotionMode(StrEnum):
    MANUAL = "MANUAL"
    AUDIO_REACTIVE = "AUDIO_REACTIVE"
    TEXT_SEMANTIC = "TEXT_SEMANTIC"
    HYBRID = "HYBRID"


ALLOWED_CORE_COMBINATIONS = {
    (InputMode.LIVE_AUDIO, ConversationMode.BYPASS, SpeechOutputMode.PASSTHROUGH),
    (InputMode.LIVE_AUDIO, ConversationMode.BYPASS, SpeechOutputMode.VOICE_CONVERSION),
    (InputMode.LIVE_AUDIO, ConversationMode.LLM_CHAT, SpeechOutputMode.TTS),
    (InputMode.TEXT, ConversationMode.BYPASS, SpeechOutputMode.TTS),
    (InputMode.TEXT, ConversationMode.LLM_CHAT, SpeechOutputMode.TTS),
}


class PipelineSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    input_mode: InputMode
    conversation_mode: ConversationMode
    speech_output_mode: SpeechOutputMode
    motion_mode: MotionMode
    voice_id: str | None = Field(default=None, max_length=128)
    voice_conversion_profile_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_combination(self) -> PipelineSpec:
        combination = (self.input_mode, self.conversation_mode, self.speech_output_mode)
        if combination not in ALLOWED_CORE_COMBINATIONS:
            raise ValueError("input/conversation/speech-output combination is not in the v1 table")
        if self.speech_output_mode is SpeechOutputMode.TTS and not self.voice_id:
            raise ValueError("voice_id is required for TTS")
        if (
            self.speech_output_mode is SpeechOutputMode.VOICE_CONVERSION
            and not self.voice_conversion_profile_id
        ):
            raise ValueError("voice_conversion_profile_id is required for VOICE_CONVERSION")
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
        return (
            self.input_mode is InputMode.TEXT or self.conversation_mode is ConversationMode.LLM_CHAT
        )

    @property
    def required_session_resources(self) -> tuple[str, ...]:
        return ("ORCHESTRATOR", "AVATAR")

    def assert_interrupt_supported(self) -> None:
        if not self.has_turns:
            raise XAvatarError(
                ErrorCode.FAILED_PRECONDITION,
                "INTERRUPT is not valid for a direct-drive pipeline",
            )
