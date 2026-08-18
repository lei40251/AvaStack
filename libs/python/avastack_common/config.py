"""应用配置模型与加载入口（对应 config/profiles/*.yaml 部署配置文件）。

职责：
- 用 Pydantic 严格模型描述整份部署配置的结构：运行时形态、加速器、安全、
  调度绑定、服务地址、存储、特性开关、认证、网络与媒体（WebRTC/LiveKit）设置；
- 在加载阶段完成“Profile 策略”交叉校验（开发 Profile 不得请求 GPU、生产必须
  内部 mTLS 等），保证非法组合在服务启动前就被拒绝（对应 FR-013 无 GPU 开发基线）；
- 提供 load_config() 统一入口，把 YAML 文档解析为不可变的 AppConfig。

设计约定：配置只描述“启动时固定的部署形态”，Session 级的业务组合
（输入/对话/语音输出/动作策略）由 avastack_common.pipeline 的 PipelineSpec
表达，两者正交、互不干扰（参见 docs/architecture/10-deployment-config.md）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    """所有配置模型共享的严格基类。

    - extra="forbid"：拒绝任何未声明的字段，配置拼写错误或多余键在加载时
      立即报错，避免“静默忽略”导致的配置漂移；
    - frozen=True：模型不可变（加载后不可再赋值），既契合
      “PipelineSpec 创建后冻结”等契约精神，也便于在多进程间安全共享。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)


class RuntimeConfig(StrictModel):
    """运行时形态配置：媒体后端、数字人引擎与进程执行方式。

    三者都是“启动时唯一确定”的部署选择，不允许按 Session 切换：
    - media_backend：媒体传输实现，开发 Profile 默认 aiortc，LiveKit Profile 用 livekit；
    - avatar_engine：数字人引擎实现；开发 mock Profile 固定为 test 测试替身，
      生产 Profile 才允许 wav2lip / ditto；
    - execution：各服务进程的编排方式（WSL 本地进程 / Docker Compose / Kubernetes）。
    """

    media_backend: Literal["aiortc", "livekit"]
    avatar_engine: Literal["test", "wav2lip", "ditto"]
    execution: Literal["wsl-processes", "compose", "kubernetes"]


class AcceleratorConfig(StrictModel):
    """GPU 加速器配置。

    required=True 表示该 Profile 必须可见 GPU；visible_devices 为可见设备
    集合（字符串 "none" 表示无 GPU）。开发 mock Profile 必须不请求任何
    加速器（FR-013：本地、无 GPU、确定性的开发环境）。
    """

    required: bool
    visible_devices: str | list[str]


class SecurityConfig(StrictModel):
    """安全基线配置。

    internal_mtls 表示服务间内部调用是否启用双向 TLS；
    生产 Profile 强制要求为 True。
    """

    internal_mtls: bool


class BindingsConfig(StrictModel):
    """各业务服务的固定绑定地址（host:port）。

    这些地址由 Scheduler 在启动时分配给各个独立进程，进程间通过
    api/proto/avastack/v1 定义的 gRPC 契约通信。
    """

    orchestrator: str
    avatar: str
    asr: str
    llm: str
    tts: str
    voice_conversion: str


class SchedulerConfig(StrictModel):
    """调度器配置：实现方式 + 各服务的绑定地址集合。"""

    implementation: Literal["static", "dynamic"]
    bindings: BindingsConfig


class ServicesConfig(StrictModel):
    """面向客户端的服务地址：Gateway（唯一公共 HTTP 入口）、Scheduler、Session Directory。"""

    gateway: str
    scheduler: str
    session_directory: str


class StorageConfig(StrictModel):
    """存储配置：实时数据（如 Valkey）的连接地址。"""

    realtime_url: str


class FeaturesConfig(StrictModel):
    """特性开关集合（Feature Flags）。

    关闭某项特性时，对应 Service 不启动、相关请求返回 MODEL_NOT_SUPPORTED
    或 FEATURE_DISABLED；例如 voice_conversion=False 时，任何
    VOICE_CONVERSION 组合都会被拒绝（参见 10-deployment-config.md）。
    """

    voice_conversion: bool
    text_input: bool
    avatar_action: bool
    audio_reactive_motion: bool
    text_semantic_motion: bool
    recording: bool
    multi_participant: bool
    external_audio_ingress: bool


class WebRtcConfig(StrictModel):
    """aiortc 媒体后端配置（仅 media_backend="aiortc" 时使用）。

    - bind_host：WebRTC 信令监听地址；
    - public_mode：对外暴露地址的方式（WSL localhost 转发或显式地址）；
    - ice_servers：STUN/TURN 服务器列表，默认空（全内网部署，不出公网）。
    """

    bind_host: str
    public_mode: Literal["wsl-localhost", "explicit"]
    ice_servers: list[dict[str, object]] = Field(default_factory=list)


class LiveKitConfig(StrictModel):
    """LiveKit 媒体后端配置（仅 media_backend="livekit" 时使用）。

    服务器与密钥文件路径均在仓库内（.local/ 或 config 目录），
    由 scripts/dev/supervisor.py 在启动前生成并收紧文件权限。
    """

    ws_url: str
    server_api_url: str
    server_config_file: str
    api_key_file: str
    api_secret_file: str


class AuthConfig(StrictModel):
    """认证实现配置：开发 Profile 用 dev-oidc，生产用 oidc。"""

    implementation: Literal["dev-oidc", "oidc"]
    issuer: str


class NetworkConfig(StrictModel):
    """网络策略配置。

    allow_public_egress=True 允许访问公网；开发 mock Profile 必须为 False
    （所有模型自托管、不依赖公网服务，见 07-requirements-slo.md）。
    """

    allow_public_egress: bool


class AppConfig(StrictModel):
    """配置根模型，对应一整份 Profile YAML 文档。

    webrtc 与 livekit 两个媒体配置段互斥，由 media_backend 决定使用哪一个、
    另一个必须为 None（由 validate_profile_policy 强制校验）。
    """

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
        # 开发 Profile（dev-*）必须满足“无 GPU、无公网、无录制/外部音频”的
        # 确定性基线，防止开发环境意外依赖真实模型或外部服务（FR-013）。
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
        # 媒体后端与对应配置段必须配对出现：aiortc 必须带 webrtc 且不得带
        # livekit；livekit 必须带 livekit 段。避免“配置了但没生效”或
        # “两者并存”的歧义。
        if self.runtime.media_backend == "aiortc" and self.webrtc is None:
            raise ValueError("aiortc profile requires webrtc settings")
        if self.runtime.media_backend == "aiortc" and self.livekit is not None:
            raise ValueError("aiortc profile cannot contain livekit settings")
        if self.runtime.media_backend == "livekit" and self.livekit is None:
            raise ValueError("livekit profile requires livekit settings")
        # 生产 Profile（prod-*）不得使用测试引擎，且必须启用内部 mTLS。
        if self.profile.startswith("prod"):
            if self.runtime.avatar_engine == "test":
                raise ValueError("test engine is forbidden in production")
            if not self.security.internal_mtls:
                raise ValueError("production requires internal mTLS")
        return self


def load_config(path: str | Path) -> AppConfig:
    """从 YAML 文件加载并校验配置。

    参数：
        path: Profile 配置文件路径（如 config/profiles/dev-wsl-mock.yaml）。
    返回：
        校验通过后冻结（不可变）的 AppConfig 实例。
    异常：
        ValueError: 文件顶层不是 YAML 对象，或内容不满足 profile 策略约束；
        pydantic.ValidationError: 字段缺失/类型错误/出现未知字段。
    """
    profile_path = Path(path)
    raw = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    # YAML 顶层必须是映射（dict），防止把数组或标量误当成配置。
    if not isinstance(raw, dict):
        raise ValueError(f"{profile_path} must contain a YAML object")
    return AppConfig.model_validate(raw)
