"""Deterministic ASR model mock core.

The package deliberately exposes plain Python objects instead of generated
protobuf classes.  This keeps the model behaviour independently testable and
leaves protocol conversion to the future gRPC adapter.
"""

from .core import (
    AsrAudioFrame,
    AsrEvent,
    AsrEventType,
    AsrFrame,
    AsrScenario,
    AudioFrame,
    ScriptedASR,
    ScriptedAsr,
    ScriptedAsrModel,
    SpeechBoundaryType,
)

__all__ = [
    "AsrAudioFrame",
    "AsrFrame",
    "AudioFrame",
    "AsrEvent",
    "AsrEventType",
    "AsrScenario",
    "ScriptedASR",
    "ScriptedAsr",
    "ScriptedAsrModel",
    "SpeechBoundaryType",
]
