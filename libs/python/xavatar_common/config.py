from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuntimeConfig(StrictModel):
    media_backend: Literal["aiortc", "livekit"]
    avatar_engine: Literal["test", "wav2lip", "ditto"]
    execution: Literal["wsl-processes", "compose", "kubernetes"]


class AcceleratorConfig(StrictModel):
    required: bool
    visible_devices: str | list[str]


class SecurityConfig(StrictModel):
    internal_mtls: bool


class BindingsConfig(StrictModel):
    orchestrator: str
    avatar: str
    asr: str
    llm: str
    tts: str
    voice_conversion: str


class SchedulerConfig(StrictModel):
    implementation: Literal["static", "dynamic"]
    bindings: BindingsConfig


class ServicesConfig(StrictModel):
    gateway: str
    scheduler: str
    session_directory: str


class StorageConfig(StrictModel):
    realtime_url: str


class FeaturesConfig(StrictModel):
    voice_conversion: bool
    text_input: bool
    avatar_action: bool
    audio_reactive_motion: bool
    text_semantic_motion: bool
    recording: bool
    multi_participant: bool
    external_audio_ingress: bool


class WebRtcConfig(StrictModel):
    bind_host: str
    public_mode: Literal["wsl-localhost", "explicit"]
    ice_servers: list[dict[str, object]] = Field(default_factory=list)


class LiveKitConfig(StrictModel):
    ws_url: str
    server_api_url: str
    server_config_file: str
    api_key_file: str
    api_secret_file: str


class AuthConfig(StrictModel):
    implementation: Literal["dev-oidc", "oidc"]
    issuer: str


class NetworkConfig(StrictModel):
    allow_public_egress: bool


class AppConfig(StrictModel):
    profile: Literal["dev-wsl-mock", "dev-wsl-livekit-mock", "local-gpu-aiortc", "prod-livekit"]
    runtime: RuntimeConfig
    accelerator: AcceleratorConfig
    security: SecurityConfig
    scheduler: SchedulerConfig
    services: ServicesConfig
    storage: StorageConfig
    features: FeaturesConfig
    auth: AuthConfig
    network: NetworkConfig
    webrtc: WebRtcConfig | None = None
    livekit: LiveKitConfig | None = None

    @model_validator(mode="after")
    def validate_profile_policy(self) -> AppConfig:
        is_dev = self.profile.startswith("dev-")
        if is_dev:
            if self.runtime.avatar_engine != "test":
                raise ValueError("development mock profiles require avatar_engine=test")
            if self.accelerator.required or self.accelerator.visible_devices != "none":
                raise ValueError("development mock profiles must not request an accelerator")
            if self.network.allow_public_egress:
                raise ValueError("development mock profiles must deny public egress")
            if self.features.recording or self.features.external_audio_ingress:
                raise ValueError("recording and external audio are forbidden in M1 profiles")
        if self.runtime.media_backend == "aiortc" and self.webrtc is None:
            raise ValueError("aiortc profile requires webrtc settings")
        if self.runtime.media_backend == "aiortc" and self.livekit is not None:
            raise ValueError("aiortc profile cannot contain livekit settings")
        if self.runtime.media_backend == "livekit" and self.livekit is None:
            raise ValueError("livekit profile requires livekit settings")
        if self.profile.startswith("prod"):
            if self.runtime.avatar_engine == "test":
                raise ValueError("test engine is forbidden in production")
            if not self.security.internal_mtls:
                raise ValueError("production requires internal mTLS")
        return self


def load_config(path: str | Path) -> AppConfig:
    profile_path = Path(path)
    raw = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{profile_path} must contain a YAML object")
    return AppConfig.model_validate(raw)
