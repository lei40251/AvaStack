"""AvaStack 公开网关（Gateway）服务实现。

本模块是平台唯一面向浏览器的 HTTP 边缘（FastAPI），承担：会话生命周期
（创建/查询/关闭）、WebRTC 与 LiveKit 媒体信令、SSE 事件桥接、命令幂等与
聚合健康检查。网关为纯控制面进程，绝不加载模型权重，跨进程调用一律走
api/proto/avastack/v1/ 定义的 gRPC 契约（FR-001/FR-020/FR-022/FR-008/FR-035）。
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal
from urllib.parse import urlparse

import grpc
import httpx
import redis.asyncio as redis
import uvicorn
from avastack.v1 import (
    avatar_pb2,
    avatar_pb2_grpc,
    common_pb2,
    orchestrator_pb2,
    orchestrator_pb2_grpc,
    scheduler_pb2,
    scheduler_pb2_grpc,
    session_directory_pb2,
    session_directory_pb2_grpc,
)
from avastack_common.config import AppConfig, load_config
from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.events import EventBuffer
from avastack_common.ids import uuid7
from avastack_common.pipeline import PipelineSpec
from avastack_common.proto import pipeline_to_proto
from fastapi import Depends, FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from grpc_health.v1 import health_pb2, health_pb2_grpc
from livekit import api as livekit_api
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

ROOT = Path(__file__).parents[4]


class StrictApiModel(BaseModel):
    """API 请求/响应模型的公共基类：禁止未声明字段（extra=forbid），保证与 OpenAPI 契约一致。"""
    model_config = ConfigDict(extra="forbid")


class ClientCapabilities(StrictApiModel):
    """客户端媒体能力：是否支持 WebRTC 及支持的视频/音频编解码器，透传给 Avatar 做媒体协商。"""
    webrtc: bool = True
    video_codecs: list[str] = Field(default_factory=lambda: ["H264", "VP8"])
    audio_codecs: list[str] = Field(default_factory=lambda: ["opus"])


class ApiPipeline(StrictApiModel):
    """API 层管线描述（枚举为小写），domain() 将其转换为领域 PipelineSpec。"""
    input_mode: Literal["live_audio", "text", "external_audio"]
    conversation_mode: Literal["bypass", "llm_chat"]
    speech_output_mode: Literal["passthrough", "voice_conversion", "tts"]
    motion_mode: Literal["manual", "audio_reactive", "text_semantic", "hybrid"]
    voice_id: str | None = None
    voice_conversion_profile_id: str | None = None

    def domain(self) -> PipelineSpec:
        """把 API 层管线枚举（小写）映射为领域 PipelineSpec（大写枚举）并做严格校验。"""
        values = self.model_dump()
        for key in ("input_mode", "conversation_mode", "speech_output_mode", "motion_mode"):
            values[key] = values[key].upper()
        return PipelineSpec.model_validate(values)


class CreateSessionRequest(StrictApiModel):
    """创建会话请求体：角色、语言、来源类型、管线与客户端能力。"""
    character_id: str = Field(min_length=1, max_length=128)
    language: str = "zh-CN"
    source_type: Literal["browser", "service"]
    pipeline: ApiPipeline
    client_capabilities: ClientCapabilities


class WebRtcOffer(StrictApiModel):
    """WebRTC Offer 请求体：SDP 与是否 ICE 重协商。"""
    type: Literal["offer"]
    sdp: str = Field(min_length=1, max_length=1_000_000)
    ice_restart: bool = False


class ApiAvatarAction(StrictApiModel):
    """数字人动作参数：通道、名称、强度、媒体时间戳对齐与打断策略。"""
    action_id: str = Field(min_length=1, max_length=128)
    channel: Literal["gesture", "expression", "gaze", "posture"]
    name: str = Field(min_length=1, max_length=128)
    intensity: float = Field(ge=0, le=1)
    start_at_media_timestamp_samples: int = Field(default=0, ge=0)
    media_timebase_hz: int = Field(default=24_000, gt=0)
    duration_ms: int = Field(ge=1, le=60_000)
    blend_in_ms: int = Field(default=0, ge=0, le=60_000)
    blend_out_ms: int = Field(default=0, ge=0, le=60_000)
    interrupt_policy: Literal["replace", "queue", "blend", "ignore_if_busy"]


class SessionEventRequest(StrictApiModel):
    """会话命令事件：打断/文本输入/数字人动作，带客户端事件 ID 做幂等。"""
    event: Literal["INTERRUPT", "TEXT_INPUT", "AVATAR_ACTION"]
    client_event_id: str = Field(min_length=1, max_length=128)
    text: str | None = Field(default=None, min_length=1, max_length=16_000)
    action: ApiAvatarAction | None = None


class ParticipantTokenRequest(StrictApiModel):
    """LiveKit 参与者令牌请求：角色与可选身份。"""
    role: Literal["controller", "viewer"]
    identity: str | None = Field(default=None, min_length=1, max_length=128)


class Principal(BaseModel):
    """鉴权后的主体：租户 ID 与主体标识。"""
    tenant_id: str
    subject: str


class GatewayRuntime:
    """网关运行时：持有 gRPC 通道、事件缓冲、幂等表与 LiveKit 客户端。"""
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.scheduler_channel = grpc.aio.insecure_channel(config.services.scheduler)
        self.directory_channel = grpc.aio.insecure_channel(config.services.session_directory)
        self.scheduler = scheduler_pb2_grpc.ResourceSchedulerServiceStub(self.scheduler_channel)
        self.directory = session_directory_pb2_grpc.SessionDirectoryServiceStub(
            self.directory_channel
        )
        self.channels: dict[str, grpc.aio.Channel] = {}
        self.idempotency: dict[tuple[str, str], str] = {}
        self.event_buffers: dict[str, EventBuffer] = {}
        self.event_bridge_tasks: dict[str, asyncio.Task[None]] = {}
        self.livekit_client: livekit_api.LiveKitAPI | None = None
        self.livekit_api_key = ""
        self.livekit_api_secret = ""
        self.livekit_sessions: dict[str, dict[str, str]] = {}
        if config.livekit is not None:
            self.livekit_api_key = (ROOT / config.livekit.api_key_file).read_text(
                encoding="utf-8"
            ).strip()
            self.livekit_api_secret = (ROOT / config.livekit.api_secret_file).read_text(
                encoding="utf-8"
            ).strip()
            self.livekit_client = livekit_api.LiveKitAPI(
                config.livekit.server_api_url,
                self.livekit_api_key,
                self.livekit_api_secret,
            )

    def channel(self, endpoint: str) -> grpc.aio.Channel:
        """按端点返回（并缓存）一个 gRPC 通道，避免重复建连。"""
        if endpoint not in self.channels:
            self.channels[endpoint] = grpc.aio.insecure_channel(endpoint)
        return self.channels[endpoint]

    async def close(self) -> None:
        """关闭全部事件桥接任务、LiveKit 客户端与所有 gRPC 通道。"""
        for task in self.event_bridge_tasks.values():
            task.cancel()
        await asyncio.gather(*self.event_bridge_tasks.values(), return_exceptions=True)
        self.event_bridge_tasks.clear()
        if self.livekit_client is not None:
            await self.livekit_client.aclose()
        await self.scheduler_channel.close()
        await self.directory_channel.close()
        await asyncio.gather(*(channel.close() for channel in self.channels.values()))

    def start_event_bridge(
        self,
        session_id: str,
        endpoint: str,
        context: common_pb2.RequestContext,
    ) -> None:
        """为会话启动 Orchestrator 事件桥接任务（幂等），把编排器事件缓冲到本地。"""
        if session_id in self.event_bridge_tasks:
            return
        self.event_buffers.setdefault(session_id, EventBuffer())
        task = asyncio.create_task(
            self._bridge_events(session_id, endpoint, context),
            name=f"orchestrator-events-{session_id}",
        )
        self.event_bridge_tasks[session_id] = task

    async def _bridge_events(
        self,
        session_id: str,
        endpoint: str,
        context: common_pb2.RequestContext,
    ) -> None:
        """订阅 Orchestrator 事件流并桥接发布到网关事件缓冲（SSE 数据源）。"""
        stub = orchestrator_pb2_grpc.OrchestratorServiceStub(self.channel(endpoint))
        request = orchestrator_pb2.SubscribeEventsRequest(
            context=context,
            session_id=session_id,
            after_event_id=0,
        )
        try:
            async for response in stub.SubscribeEvents(request):
                await publish_gateway_event(
                    self.event_buffers[session_id],
                    response,
                    fallback_generation=context.generation,
                )
        except (asyncio.CancelledError, grpc.aio.AioRpcError):
            return

    async def stop_event_bridge(self, session_id: str) -> None:
        """取消并清理会话的事件桥接任务。"""
        task = self.event_bridge_tasks.pop(session_id, None)
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def sync_generation(
        self,
        record: session_directory_pb2.SessionRecord,
        generation: int,
        context: common_pb2.RequestContext,
    ) -> session_directory_pb2.SessionRecord:
        """Persist the Orchestrator generation without overwriting concurrent state."""
        current = record
        for attempt in range(3):
            if generation <= current.generation:
                return current
            desired = session_directory_pb2.SessionRecord()
            desired.CopyFrom(current)
            desired.generation = generation
            try:
                return await self.directory.CompareAndSetSession(
                    session_directory_pb2.CompareAndSetSessionRequest(
                        context=context,
                        session_id=current.session_id,
                        expected_version=current.version,
                        desired=desired,
                    )
                )
            except grpc.aio.AioRpcError as error:
                if error.code() != grpc.StatusCode.ABORTED or attempt == 2:
                    raise
                current = await self.directory.GetSession(
                    session_directory_pb2.GetSessionRequest(
                        context=context,
                        session_id=current.session_id,
                    )
                )
        return current

    async def health_snapshot(self) -> dict[str, object]:
        """聚合探测全部依赖，返回含逐服务状态与汇总的健康快照。"""
        checks = [
            self._grpc_health(
                "session-directory",
                self.config.services.session_directory,
                "avastack.v1.SessionDirectoryService",
            ),
            self._grpc_health(
                "scheduler",
                self.config.services.scheduler,
                "avastack.v1.ResourceSchedulerService",
            ),
            self._grpc_health("asr", self.config.scheduler.bindings.asr, "avastack.v1.AsrService"),
            self._grpc_health("llm", self.config.scheduler.bindings.llm, "avastack.v1.LlmService"),
            self._grpc_health("tts", self.config.scheduler.bindings.tts, "avastack.v1.TtsService"),
            self._grpc_health(
                "voice-conversion",
                self.config.scheduler.bindings.voice_conversion,
                "avastack.v1.VoiceConversionService",
            ),
            self._grpc_health(
                "avatar",
                self.config.scheduler.bindings.avatar,
                "avastack.v1.AvatarWorkerService",
            ),
            self._grpc_health(
                "orchestrator",
                self.config.scheduler.bindings.orchestrator,
                "avastack.v1.OrchestratorService",
            ),
            self._valkey_health(),
            self._http_health("web-console", "http://127.0.0.1:5173/"),
        ]
        if self.config.livekit is not None:
            checks.append(self._tcp_health("livekit", self.config.livekit.server_api_url))
        services = [
            {
                "name": "gateway",
                "kind": "http",
                "endpoint": self.config.services.gateway,
                "status": "healthy",
                "latency_ms": 0,
                "detail": "request served",
            },
            *await asyncio.gather(*checks),
        ]
        healthy = sum(item["status"] == "healthy" for item in services)
        return {
            "status": "healthy" if healthy == len(services) else "degraded",
            "profile": self.config.profile,
            "media_backend": self.config.runtime.media_backend,
            "checked_at": datetime.now(UTC).isoformat(),
            "summary": {"healthy": healthy, "total": len(services)},
            "services": services,
        }

    async def _grpc_health(self, name: str, endpoint: str, service: str) -> dict[str, object]:
        """经 gRPC Health 服务探测某依赖的健康状态（1 秒超时）。"""
        started = perf_counter()
        try:
            response = await health_pb2_grpc.HealthStub(self.channel(endpoint)).Check(
                health_pb2.HealthCheckRequest(service=service), timeout=1
            )
            serving = response.status == health_pb2.HealthCheckResponse.SERVING
            return _health_result(
                name,
                "grpc",
                endpoint,
                "healthy" if serving else "degraded",
                started,
                health_pb2.HealthCheckResponse.ServingStatus.Name(response.status),
            )
        except grpc.aio.AioRpcError as error:
            return _health_result(name, "grpc", endpoint, "down", started, error.code().name)

    async def _valkey_health(self) -> dict[str, object]:
        """PING Valkey/Redis 探测健康状态（1 秒超时）。"""
        started = perf_counter()
        client = redis.from_url(self.config.storage.realtime_url)
        try:
            await asyncio.wait_for(client.ping(), timeout=1)
            return _health_result(
                "valkey", "redis", self.config.storage.realtime_url, "healthy", started, "PONG"
            )
        except (TimeoutError, RedisError) as error:
            return _health_result(
                "valkey",
                "redis",
                self.config.storage.realtime_url,
                "down",
                started,
                type(error).__name__,
            )
        finally:
            await client.aclose()

    @staticmethod
    async def _http_health(name: str, endpoint: str) -> dict[str, object]:
        """HTTP GET 探测 web 控制台健康状态。"""
        started = perf_counter()
        try:
            async with httpx.AsyncClient(timeout=1) as client:
                response = await client.get(endpoint)
            status = "healthy" if response.is_success else "degraded"
            return _health_result(
                name, "http", endpoint, status, started, f"HTTP {response.status_code}"
            )
        except httpx.HTTPError as error:
            return _health_result(name, "http", endpoint, "down", started, type(error).__name__)

    @staticmethod
    async def _tcp_health(name: str, endpoint: str) -> dict[str, object]:
        """TCP 建连探测（LiveKit）健康状态。"""
        started = perf_counter()
        parsed = urlparse(endpoint)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1)
            writer.close()
            await writer.wait_closed()
            return _health_result(
                name, "tcp", f"{host}:{port}", "healthy", started, "connected"
            )
        except (OSError, TimeoutError) as error:
            return _health_result(
                name, "tcp", f"{host}:{port}", "down", started, type(error).__name__
            )

    async def create_livekit_session(
        self, session_id: str
    ) -> tuple[common_pb2.LiveKitJoin, dict[str, object]]:
        """创建 LiveKit 房间并为 controller/avatar 两个参与者签发令牌（FR-020）。"""
        if self.livekit_client is None or self.config.livekit is None:
            raise AvaStackError(ErrorCode.FEATURE_DISABLED, "LiveKit profile is not active")
        room_name = f"xa-{session_id}"
        controller_identity = f"controller-{session_id}"
        avatar_identity = f"avatar-{session_id}"
        await self.livekit_client.room.create_room(
            livekit_api.CreateRoomRequest(
                name=room_name,
                empty_timeout=60,
                departure_timeout=10,
                max_participants=20,
            )
        )
        controller_token = self.livekit_token(
            room_name, controller_identity, role="controller"
        )
        avatar_token = self.livekit_token(room_name, avatar_identity, role="avatar")
        media: dict[str, object] = {
            "transport": "livekit-room",
            "ws_url": self.config.livekit.ws_url,
            "room_name": room_name,
            "participant_token": controller_token,
            "participant_identity": controller_identity,
            "role": "controller",
            "recording": {"enabled": False},
        }
        self.livekit_sessions[session_id] = {
            "room_name": room_name,
            "controller_identity": controller_identity,
            "participant_token": controller_token,
        }
        return (
            common_pb2.LiveKitJoin(
                ws_url=self.config.livekit.ws_url,
                room_name=room_name,
                participant_token=avatar_token,
                controller_identity=controller_identity,
                controller_version=1,
            ),
            media,
        )

    def livekit_token(self, room_name: str, identity: str, *, role: str) -> str:
        """签发带作用域权限（发布源限制）的 LiveKit 访问令牌。"""
        can_publish = role in {"controller", "avatar"}
        sources = ["microphone"] if role == "controller" else ["microphone", "camera"]
        grants = livekit_api.VideoGrants(
            room_join=True,
            room=room_name,
            can_publish=can_publish,
            can_subscribe=True,
            can_publish_data=False,
            can_publish_sources=sources if can_publish else [],
            hidden=False,
        )
        return (
            livekit_api.AccessToken(self.livekit_api_key, self.livekit_api_secret)
            .with_identity(identity)
            .with_name(identity)
            .with_metadata(json.dumps({"role": role}))
            .with_grants(grants)
            .with_ttl(timedelta(minutes=10))
            .to_jwt()
        )

    async def delete_livekit_session(self, session_id: str) -> None:
        """删除 LiveKit 房间并清理本地记录。"""
        info = self.livekit_sessions.pop(session_id, None)
        if info is None or self.livekit_client is None:
            return
        await self.livekit_client.room.delete_room(
            livekit_api.DeleteRoomRequest(room=info["room_name"])
        )


def _health_result(
    name: str,
    kind: str,
    endpoint: str,
    status: str,
    started: float,
    detail: str,
) -> dict[str, object]:
    return {
        "name": name,
        "kind": kind,
        "endpoint": endpoint,
        "status": status,
        "latency_ms": round((perf_counter() - started) * 1000, 1),
        "detail": detail,
    }


def request_context(request_id: str, tenant_id: str, session_id: str = "", generation: int = 1):
    """构造 gRPC RequestContext（request_id 兼作 trace_id）。"""
    return common_pb2.RequestContext(
        request_id=request_id,
        trace_id=request_id,
        tenant_id=tenant_id,
        session_id=session_id,
        generation=generation,
    )


def api_pipeline(pipeline: PipelineSpec) -> dict[str, object]:
    """把 PipelineSpec 转为对外 API 的 JSON 表示（枚举转小写）。"""
    payload = pipeline.model_dump(mode="json", exclude_none=True)
    for key in ("input_mode", "conversation_mode", "speech_output_mode", "motion_mode"):
        payload[key] = str(payload[key]).lower()
    return payload


def resource_endpoint(binding: scheduler_pb2.ResourceBindings, kind: int) -> str:
    """从调度器绑定中取出指定资源种类的端点。"""
    for item in binding.resources:
        if item.kind == kind:
            return item.endpoint.endpoint
    raise AvaStackError(ErrorCode.INTERNAL, "Scheduler omitted a required binding")


def session_json(
    record: session_directory_pb2.SessionRecord, config: AppConfig
) -> dict[str, object]:
    """把会话记录转为对外 API JSON（含媒体与 avatar 能力描述）。"""
    pipeline = PipelineSpec(
        input_mode=common_pb2.InputMode.Name(record.pipeline_spec.input_mode).removeprefix(
            "INPUT_MODE_"
        ),
        conversation_mode=common_pb2.ConversationMode.Name(
            record.pipeline_spec.conversation_mode
        ).removeprefix("CONVERSATION_MODE_"),
        speech_output_mode=common_pb2.SpeechOutputMode.Name(
            record.pipeline_spec.speech_output_mode
        ).removeprefix("SPEECH_OUTPUT_MODE_"),
        motion_mode=common_pb2.MotionMode.Name(record.pipeline_spec.motion_mode).removeprefix(
            "MOTION_MODE_"
        ),
        voice_id=record.pipeline_spec.voice_id or None,
        voice_conversion_profile_id=record.pipeline_spec.voice_conversion_profile_id or None,
    )
    return {
        "session_id": record.session_id,
        "pipeline": api_pipeline(pipeline),
        "status": common_pb2.SessionStatus.Name(record.status).removeprefix("SESSION_STATUS_"),
        "generation": record.generation,
        "expires_at": datetime.fromtimestamp(record.expires_at_unix_ms / 1000, UTC).isoformat()
        if record.expires_at_unix_ms
        else None,
        "media": {
            "transport": "aiortc-direct"
            if config.runtime.media_backend == "aiortc"
            else "livekit-room",
            "offer_url": f"/api/v1/sessions/{record.session_id}/webrtc/offer"
            if config.runtime.media_backend == "aiortc"
            else None,
            "ice_servers": [],
            "recording": {"enabled": False},
        },
        "avatar": {
            "engine": config.runtime.avatar_engine,
            "capabilities": [
                "lip_sync",
                "gesture",
                "expression",
                "gaze",
                "posture",
                "audio_reactive",
                "text_semantic",
            ],
        },
    }


async def publish_gateway_event(
    buffer: EventBuffer,
    response: orchestrator_pb2.OrchestratorEvent,
    *,
    fallback_generation: int,
) -> None:
    """把 Orchestrator 事件翻译为网关 SSE 事件并发布到事件缓冲。"""
    event_name = response.WhichOneof("event")
    event_type = {
        "session_state": "session.state",
        "turn_state": "turn.state",
        "asr_transcript": (
            "asr.final" if response.asr_transcript.is_final else "asr.partial"
        ),
        "interrupt_ack": "interrupt.ack",
        "action_accepted": "action.ack",
        "action_rejected": "action.rejected",
        "action_completed": "action.completed",
        "error": "error",
        "session_ended": "session.ended",
    }.get(event_name, "session.state")
    payload: dict[str, object] = {
        "generation": response.context.generation or fallback_generation,
        "orchestrator_event_id": response.event_id,
    }
    if event_name == "session_state":
        payload.update(
            {
                "status": common_pb2.SessionStatus.Name(
                    response.session_state.status
                ).removeprefix("SESSION_STATUS_"),
                "detail": response.session_state.detail,
            }
        )
    elif event_name == "turn_state":
        payload.update(
            {
                "turn_id": response.turn_state.turn_id,
                "status": common_pb2.TurnStatus.Name(response.turn_state.status).removeprefix(
                    "TURN_STATUS_"
                ),
                "text": response.turn_state.text,
            }
        )
    elif event_name == "asr_transcript":
        payload.update(
            {
                "utterance_id": response.asr_transcript.utterance_id,
                "revision": response.asr_transcript.revision,
                "text": response.asr_transcript.text,
                "is_final": response.asr_transcript.is_final,
            }
        )
    elif event_name == "interrupt_ack":
        payload.update(
            {
                "generation": response.interrupt_ack.generation,
                "force_flushed": response.interrupt_ack.force_flushed,
            }
        )
    elif event_name in {"action_accepted", "action_rejected", "action_completed"}:
        action_result = getattr(response, event_name)
        payload["action_id"] = action_result.action_id
    elif event_name == "session_ended":
        payload["reason"] = response.session_ended.reason
    await buffer.publish(event_type, payload)


async def principal(authorization: Annotated[str | None, Header()] = None) -> Principal:
    """鉴权依赖：校验 Bearer dev-token，返回开发主体（tenant-dev/developer）。"""
    if authorization != "Bearer dev-token":
        raise AvaStackError(ErrorCode.UNAUTHENTICATED, "valid Bearer token is required")
    return Principal(tenant_id="tenant-dev", subject="developer")


def create_app(config_path: str | Path | None = None) -> FastAPI:
    """装配 FastAPI 应用：CORS、请求 ID 中间件、异常处理、健康检查与全部路由。"""
    path = Path(config_path) if config_path else ROOT / "config/profiles/dev-wsl-mock.yaml"
    config = load_config(path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = GatewayRuntime(config)
        yield
        await app.state.runtime.close()

    app = FastAPI(title="AvaStack Gateway", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def request_identity(request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID") or uuid7()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(AvaStackError)
    async def avastack_error_handler(request: Request, error: AvaStackError):
        return JSONResponse(
            status_code=error.http_status,
            content=error.as_dict(getattr(request.state, "request_id", uuid7())),
        )

    @app.exception_handler(grpc.aio.AioRpcError)
    async def grpc_error_handler(request: Request, error: grpc.aio.AioRpcError):
        status = 503 if error.code() == grpc.StatusCode.UNAVAILABLE else 409
        return JSONResponse(
            status_code=status,
            content={
                "error": {
                    "code": "UPSTREAM_UNAVAILABLE" if status == 503 else "SESSION_STATE_CONFLICT",
                    "message": error.details() or error.code().name,
                    "request_id": getattr(request.state, "request_id", uuid7()),
                    "retryable": status == 503,
                    "retry_after_ms": 100 if status == 503 else 0,
                    "details": {},
                }
            },
        )

    def runtime(request: Request) -> GatewayRuntime:
        return request.app.state.runtime

    @app.get("/livez", include_in_schema=False)
    async def livez():
        """存活探针：进程存活即返回 200。"""
        return {"status": "live"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(rt: GatewayRuntime = Depends(runtime)):
        """就绪探针：依赖全健康返回 200，否则 503。"""
        snapshot = await rt.health_snapshot()
        status = 200 if snapshot["status"] == "healthy" else 503
        return JSONResponse(status_code=status, content=snapshot)

    @app.get("/api/v1/dev/health", include_in_schema=False)
    async def dev_health(
        _caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """鉴权后的聚合健康检查端点。"""
        return await rt.health_snapshot()

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        """Prometheus 文本指标（当前为占位）。"""
        return Response("avastack_gateway_ready 1\n", media_type="text/plain")

    @app.post("/api/v1/sessions", status_code=201)
    async def create_session(
        body: CreateSessionRequest,
        request: Request,
        caller: Principal = Depends(principal),
        idempotency_key: str = Header(alias="Idempotency-Key"),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """创建会话：获取资源、拉起 Avatar/Orchestrator、登记目录（幂等）。"""
        pipeline = body.pipeline.domain()
        if (
            pipeline.input_mode.value == "EXTERNAL_AUDIO"
            and not config.features.external_audio_ingress
        ):
            raise AvaStackError(ErrorCode.FEATURE_DISABLED, "external audio is disabled")
        idem_key = (caller.tenant_id, idempotency_key)
        existing_id = rt.idempotency.get(idem_key)
        if existing_id:
            existing = await rt.directory.GetSession(
                session_directory_pb2.GetSessionRequest(
                    context=request_context(
                        request.state.request_id, caller.tenant_id, existing_id
                    ),
                    session_id=existing_id,
                )
            )
            result = session_json(existing, config)
            if existing_id in rt.livekit_sessions:
                cached = rt.livekit_sessions[existing_id]
                result["media"] = {
                    "transport": "livekit-room",
                    "ws_url": config.livekit.ws_url if config.livekit else "",
                    "room_name": cached["room_name"],
                    "participant_token": cached["participant_token"],
                    "participant_identity": cached["controller_identity"],
                    "role": "controller",
                    "recording": {"enabled": False},
                }
            return result

        session_id = uuid7()
        context = request_context(request.state.request_id, caller.tenant_id, session_id)
        binding = await rt.scheduler.AcquireResources(
            scheduler_pb2.AcquireResourcesRequest(
                context=context,
                scope=common_pb2.LEASE_SCOPE_SESSION,
                scope_id=session_id,
                tenant_id=caller.tenant_id,
                idempotency_key=idempotency_key,
                requirements=[
                    scheduler_pb2.ResourceRequirement(
                        kind=scheduler_pb2.RESOURCE_KIND_ORCHESTRATOR
                    ),
                    scheduler_pb2.ResourceRequirement(kind=scheduler_pb2.RESOURCE_KIND_AVATAR),
                ],
            )
        )
        avatar_endpoint = resource_endpoint(binding, scheduler_pb2.RESOURCE_KIND_AVATAR)
        orchestrator_endpoint = resource_endpoint(binding, scheduler_pb2.RESOURCE_KIND_ORCHESTRATOR)
        livekit_join = common_pb2.LiveKitJoin()
        livekit_media: dict[str, object] | None = None
        if config.runtime.media_backend == "livekit":
            livekit_join, livekit_media = await rt.create_livekit_session(session_id)
        avatar = avatar_pb2_grpc.AvatarWorkerServiceStub(rt.channel(avatar_endpoint))
        avatar_response = await avatar.CreateAvatarSession(
            avatar_pb2.CreateAvatarSessionRequest(
                context=context,
                session_id=session_id,
                character_id=body.character_id,
                pipeline_spec=pipeline_to_proto(pipeline),
                client_capabilities=common_pb2.ClientCapabilities(
                    webrtc=body.client_capabilities.webrtc,
                    video_codecs=body.client_capabilities.video_codecs,
                    audio_codecs=body.client_capabilities.audio_codecs,
                ),
                orchestrator_endpoint=common_pb2.InstanceEndpoint(
                    instance_id=f"static-{orchestrator_endpoint.replace(':', '-')}",
                    endpoint=orchestrator_endpoint,
                    model_id="test",
                ),
                language=body.language,
                livekit_join=livekit_join,
            )
        )
        orchestrator = orchestrator_pb2_grpc.OrchestratorServiceStub(
            rt.channel(orchestrator_endpoint)
        )
        await orchestrator.StartSession(
            orchestrator_pb2.StartSessionRequest(
                context=context,
                session_id=session_id,
                pipeline_spec=pipeline_to_proto(pipeline),
                orchestrator_binding=binding,
                avatar_binding=binding,
                avatar_session_id=avatar_response.avatar_session_id,
                expected_generation=1,
            )
        )
        record = await rt.directory.CreateSession(
            session_directory_pb2.SessionRecord(
                session_id=session_id,
                tenant_id=caller.tenant_id,
                pipeline_spec=pipeline_to_proto(pipeline),
                status=common_pb2.SESSION_STATUS_ACTIVE,
                version=1,
                generation=1,
                session_lease_id=binding.lease_id,
                orchestrator_endpoint=common_pb2.InstanceEndpoint(
                    instance_id=f"static-{orchestrator_endpoint.replace(':', '-')}",
                    endpoint=orchestrator_endpoint,
                    model_id="test",
                ),
                avatar_endpoint=common_pb2.InstanceEndpoint(
                    instance_id=f"static-{avatar_endpoint.replace(':', '-')}",
                    endpoint=avatar_endpoint,
                    model_id="test",
                ),
                avatar_session_id=avatar_response.avatar_session_id,
                character_id=body.character_id,
            )
        )
        rt.idempotency[idem_key] = session_id
        rt.event_buffers[session_id] = EventBuffer()
        rt.start_event_bridge(session_id, orchestrator_endpoint, context)
        result = session_json(record, config)
        if livekit_media is not None:
            result["media"] = livekit_media
        return result

    @app.get("/api/v1/sessions/{session_id}")
    async def get_session(
        session_id: str,
        request: Request,
        caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """查询会话记录。"""
        record = await rt.directory.GetSession(
            session_directory_pb2.GetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
            )
        )
        return session_json(record, config)

    @app.post("/api/v1/sessions/{session_id}/webrtc/offer")
    async def negotiate_offer(
        session_id: str,
        body: WebRtcOffer,
        request: Request,
        caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """WebRTC Offer/Answer 信令：转发给绑定的 Avatar 完成协商。"""
        record = await rt.directory.GetSession(
            session_directory_pb2.GetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
            )
        )
        stub = avatar_pb2_grpc.AvatarWorkerServiceStub(rt.channel(record.avatar_endpoint.endpoint))
        result = await stub.NegotiateWebRtc(
            avatar_pb2.NegotiateWebRtcRequest(
                context=request_context(
                    request.state.request_id, caller.tenant_id, session_id, record.generation
                ),
                session_id=session_id,
                avatar_session_id=record.avatar_session_id,
                type=body.type,
                sdp=body.sdp,
                ice_restart=body.ice_restart,
            )
        )
        return {"type": result.type, "sdp": result.sdp}

    @app.post("/api/v1/sessions/{session_id}/participants/token")
    async def issue_participant_token(
        session_id: str,
        body: ParticipantTokenRequest,
        request: Request,
        caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """为 LiveKit 会话签发 controller/viewer 令牌。"""
        await rt.directory.GetSession(
            session_directory_pb2.GetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
            )
        )
        info = rt.livekit_sessions.get(session_id)
        if info is None or config.livekit is None:
            raise AvaStackError(ErrorCode.FEATURE_DISABLED, "Session does not use LiveKit")
        if body.role == "controller":
            identity = info["controller_identity"]
        else:
            identity = body.identity or f"viewer-{uuid7()}"
        return {
            "ws_url": config.livekit.ws_url,
            "room_name": info["room_name"],
            "participant_identity": identity,
            "role": body.role,
            "participant_token": rt.livekit_token(
                info["room_name"], identity, role=body.role
            ),
            "expires_in_seconds": 600,
        }

    @app.post("/api/v1/sessions/{session_id}/events", status_code=202)
    async def submit_event(
        session_id: str,
        body: SessionEventRequest,
        request: Request,
        caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """提交命令（文本/打断/动作），转发 Orchestrator 并同步 generation。"""
        record = await rt.directory.GetSession(
            session_directory_pb2.GetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
            )
        )
        context = request_context(
            request.state.request_id, caller.tenant_id, session_id, record.generation
        )
        command = orchestrator_pb2.OrchestratorCommand(context=context)
        if body.event == "TEXT_INPUT":
            if body.text is None:
                raise AvaStackError(ErrorCode.INVALID_REQUEST, "TEXT_INPUT requires text")
            command.text_input.CopyFrom(
                orchestrator_pb2.TextInputCommand(
                    client_event_id=body.client_event_id, text=body.text
                )
            )
        elif body.event == "INTERRUPT":
            command.interrupt.CopyFrom(
                orchestrator_pb2.InterruptCommand(client_event_id=body.client_event_id)
            )
        else:
            if body.action is None:
                raise AvaStackError(ErrorCode.INVALID_REQUEST, "AVATAR_ACTION requires action")
            action = body.action
            command.avatar_action.CopyFrom(
                orchestrator_pb2.AvatarActionCommand(
                    client_event_id=body.client_event_id,
                    action=common_pb2.AvatarAction(
                        context=context,
                        action_id=action.action_id,
                        channel=common_pb2.AvatarActionChannel.Value(
                            f"AVATAR_ACTION_CHANNEL_{action.channel.upper()}"
                        ),
                        name=action.name,
                        intensity=action.intensity,
                        start_at_media_timestamp_samples=action.start_at_media_timestamp_samples,
                        media_timebase_hz=action.media_timebase_hz,
                        duration_ms=action.duration_ms,
                        blend_in_ms=action.blend_in_ms,
                        blend_out_ms=action.blend_out_ms,
                        interrupt_policy=common_pb2.AvatarActionInterruptPolicy.Value(
                            f"AVATAR_ACTION_INTERRUPT_POLICY_{action.interrupt_policy.upper()}"
                        ),
                        source=common_pb2.AVATAR_ACTION_SOURCE_API,
                        priority=40,
                    ),
                )
            )

        async def one_command() -> AsyncIterator[orchestrator_pb2.OrchestratorCommand]:
            yield command

        stub = orchestrator_pb2_grpc.OrchestratorServiceStub(
            rt.channel(record.orchestrator_endpoint.endpoint)
        )
        received = False
        response_generation = record.generation
        async for response in stub.SessionEvents(one_command()):
            received = True
            response_generation = max(response_generation, response.context.generation)
        if not received:
            raise AvaStackError(ErrorCode.UNAVAILABLE, "Orchestrator returned no event")
        await rt.sync_generation(record, response_generation, context)
        return {"client_event_id": body.client_event_id, "accepted": True}

    @app.get("/api/v1/sessions/{session_id}/events")
    async def stream_events(
        session_id: str,
        request: Request,
        caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
        last_event_id: Annotated[int, Header(alias="Last-Event-ID")] = 0,
    ):
        """SSE 事件流：有界回放 + 心跳 + Last-Event-ID 断点续传（FR-022）。"""
        await rt.directory.GetSession(
            session_directory_pb2.GetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
            )
        )
        buffer = rt.event_buffers.setdefault(session_id, EventBuffer())

        async def generate():
            if buffer.has_gap(last_event_id):
                snapshot = await buffer.publish("session.snapshot", {"session_id": session_id})
                data = json.dumps(snapshot.data)
                yield f"id: {snapshot.event_id}\nevent: session.snapshot\ndata: {data}\n\n"
            subscription = buffer.subscribe(last_event_id)
            next_event = asyncio.create_task(anext(subscription), name=f"sse-{session_id}")
            try:
                while True:
                    done, _ = await asyncio.wait({next_event}, timeout=15)
                    if not done:
                        yield ": heartbeat\n\n"
                        continue
                    event = next_event.result()
                    next_event = asyncio.create_task(anext(subscription), name=f"sse-{session_id}")
                    payload = {
                        "event_id": event.event_id,
                        "session_id": session_id,
                        "generation": int(event.data.get("generation", 1)),
                        "server_time": datetime.now(UTC).isoformat(),
                        "type": event.event_type,
                        "payload": event.data,
                    }
                    data = json.dumps(payload)
                    yield f"id: {event.event_id}\nevent: {event.event_type}\ndata: {data}\n\n"
            finally:
                next_event.cancel()
                await asyncio.gather(next_event, return_exceptions=True)
                await subscription.aclose()

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.delete("/api/v1/sessions/{session_id}", status_code=202)
    async def delete_session(
        session_id: str,
        request: Request,
        caller: Principal = Depends(principal),
        rt: GatewayRuntime = Depends(runtime),
    ):
        """关闭会话：级联关闭 Avatar/Orchestrator/LiveKit 并释放租约。"""
        record = await rt.directory.GetSession(
            session_directory_pb2.GetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
            )
        )
        if record.status == common_pb2.SESSION_STATUS_TERMINATED:
            return Response(status_code=204)
        desired = session_directory_pb2.SessionRecord()
        desired.CopyFrom(record)
        desired.status = common_pb2.SESSION_STATUS_TERMINATING
        terminating = await rt.directory.CompareAndSetSession(
            session_directory_pb2.CompareAndSetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
                expected_version=record.version,
                desired=desired,
            )
        )
        avatar = avatar_pb2_grpc.AvatarWorkerServiceStub(
            rt.channel(record.avatar_endpoint.endpoint)
        )
        await avatar.CloseAvatarSession(
            avatar_pb2.CloseAvatarSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
                avatar_session_id=record.avatar_session_id,
                reason="client_delete",
            )
        )
        orchestrator = orchestrator_pb2_grpc.OrchestratorServiceStub(
            rt.channel(record.orchestrator_endpoint.endpoint)
        )
        await orchestrator.StopSession(
            orchestrator_pb2.StopSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
                reason="client_delete",
            )
        )
        await rt.stop_event_bridge(session_id)
        await rt.delete_livekit_session(session_id)
        await rt.scheduler.ReleaseLease(
            scheduler_pb2.ReleaseLeaseRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                lease_id=record.session_lease_id,
            )
        )
        terminated = session_directory_pb2.SessionRecord()
        terminated.CopyFrom(terminating)
        terminated.status = common_pb2.SESSION_STATUS_TERMINATED
        terminated.purge_after_unix_ms = int(datetime.now(UTC).timestamp() * 1000) + 86_400_000
        result = await rt.directory.CompareAndSetSession(
            session_directory_pb2.CompareAndSetSessionRequest(
                context=request_context(request.state.request_id, caller.tenant_id, session_id),
                session_id=session_id,
                expected_version=terminating.version,
                desired=terminated,
            )
        )
        return session_json(result, config)

    return app


app = create_app(os.environ.get("AVASTACK_CONFIG"))


if __name__ == "__main__":
    host, port = os.environ.get("AVASTACK_BIND", "127.0.0.1:8080").rsplit(":", 1)
    uvicorn.run(app, host=host, port=int(port), log_config=None)
