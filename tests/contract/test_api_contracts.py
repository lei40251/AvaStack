"""Dependency-free checks for the frozen M0 API contract.

These checks intentionally inspect the source artifacts rather than importing
generated protobuf modules. The repository may be bootstrapped on a machine
without Buf/protoc; generated package markers explicitly document that state.
"""
# 本文件对应 TEST-CT-001（OpenAPI/protobuf lint、生成与兼容性的静态替代）
# 与 FR-021（开发/生产保持同一契约）：直接检查 api/ 下的 proto、OpenAPI
# 与 Buf 源产物和生成标记，不导入生成的 protobuf 模块，从而不依赖
# Buf/protoc 环境即可执行契约验证（详见上方模块说明）。

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "api"
PROTO = API / "proto" / "avastack" / "v1"
OPENAPI = API / "openapi" / "gateway-v1.yaml"


class ApiContractTests(unittest.TestCase):
    """M0 冻结 API 契约的静态断言集合（TEST-CT-001）。

    覆盖 proto 源文件清单与 package、各服务 RPC/消息字段、错误码枚举、
    OpenAPI 路径/事件/错误封装，以及 PipelineSpec 与 AvatarAction 的
    边界约束（FR-032 / FR-035）；同时确认 M1 未启用的能力
    （external audio、call-authorizations）不在契约中出现。
    """
    def read(self, path: Path) -> str:
        """以 UTF-8 读取契约源文件内容，供各断言使用。"""
        return path.read_text(encoding="utf-8")

    def assert_proto(self, filename: str, *needles: str) -> str:
        """断言指定 proto 文件存在、声明 package avastack.v1 且包含全部 needle 片段。

        任一条件不满足即测试失败（契约缺失/漂移即视为破坏性变更）。
        """
        path = PROTO / filename
        self.assertTrue(path.is_file(), f"missing API source: {path}")
        text = self.read(path)
        self.assertIn("package avastack.v1;", text)
        for needle in needles:
            self.assertIn(needle, text, f"{filename} missing {needle!r}")
        return text

    def test_api_source_inventory_and_package(self) -> None:
        """proto 源文件清单与 package 声明（TEST-CT-001）。

        断言 proto 目录只包含 9 个预期的契约文件（不含 external_audio.proto
        与 media.proto，确认外部电话/媒体扩展未进入 M1 契约）；每个文件
        均为 proto3 语法且声明 package avastack.v1。
        """
        expected = {
            "common.proto",
            "scheduler.proto",
            "session_directory.proto",
            "orchestrator.proto",
            "asr.proto",
            "llm.proto",
            "tts.proto",
            "voice_conversion.proto",
            "avatar.proto",
        }
        actual = {p.name for p in PROTO.glob("*.proto")}
        self.assertEqual(actual, expected)
        self.assertFalse((PROTO / "external_audio.proto").exists())
        self.assertFalse((PROTO / "media.proto").exists())
        for path in PROTO.glob("*.proto"):
            self.assertIn('syntax = "proto3";', self.read(path))
            self.assertIn("package avastack.v1;", self.read(path))

    def test_common_pipeline_action_generation_and_errors(self) -> None:
        """common.proto 公共类型契约（TEST-CT-001/020，FR-032/FR-035）。

        断言 PipelineSpec 四个模式字段（input/conversation/speech_output/
        motion）与 generation、AvatarAction 及其 source 字段存在；请求
        上下文公共字段（request_id、trace_id、tenant_id、session_id、
        generation、deadline_unix_ms）存在；错误码枚举包含 Gateway 对外
        暴露的全部业务错误码（错误映射契约，见 TEST-CT-008）。
        """
        text = self.assert_proto(
            "common.proto",
            "enum InputMode",
            "INPUT_MODE_LIVE_AUDIO = 1;",
            "INPUT_MODE_TEXT = 2;",
            "INPUT_MODE_EXTERNAL_AUDIO = 3;",
            "enum ConversationMode",
            "enum SpeechOutputMode",
            "enum MotionMode",
            "message PipelineSpec",
            "InputMode input_mode = 1;",
            "ConversationMode conversation_mode = 2;",
            "SpeechOutputMode speech_output_mode = 3;",
            "MotionMode motion_mode = 4;",
            "uint64 generation = 5;",
            "message AvatarAction",
            "AvatarActionSource source = 13;",
        )
        for field in (
            "request_id",
            "trace_id",
            "tenant_id",
            "session_id",
            "generation",
            "deadline_unix_ms",
        ):
            self.assertRegex(text, rf"\b{field}\s*=")
        for code in (
            "INVALID_REQUEST",
            "UNAUTHENTICATED",
            "PERMISSION_DENIED",
            "SESSION_NOT_FOUND",
            "SESSION_STATE_CONFLICT",
            "MODEL_NOT_SUPPORTED",
            "UNSUPPORTED_ACTION",
            "SESSION_CAPACITY_EXHAUSTED",
            "DEADLINE_EXCEEDED",
            "UPSTREAM_UNAVAILABLE",
            "LEASE_EXPIRED",
            "INTERNAL_ERROR",
        ):
            self.assertIn(code, text)

    def test_scheduler_contract_and_lease_scopes(self) -> None:
        """Scheduler 契约与租约 Scope（TEST-CT-002，FR-009）。

        断言 ResourceSchedulerService 的 Acquire/Renew/Release 与
        RegisterInstance/Heartbeat/BeginDrain RPC 签名，租约请求携带
        scope/scope_id/requirements 字段，且 common.proto 定义
        SESSION/STREAM/TASK 三种 LeaseScope；租约绑定 owner_instance_id
        与 owner_epoch（TEST-CT-016 唯一 Owner 的字段基础）。
        """
        text = self.assert_proto(
            "scheduler.proto",
            "service ResourceSchedulerService",
            "rpc AcquireResources(AcquireResourcesRequest) returns (ResourceBindings);",
            "rpc RenewLease(RenewLeaseRequest) returns (Lease);",
            "rpc ReleaseLease(ReleaseLeaseRequest) returns (google.protobuf.Empty);",
            "rpc RegisterInstance(RegisterInstanceRequest) returns (InstanceRegistration);",
            "rpc Heartbeat(HeartbeatRequest) returns (HeartbeatResponse);",
            "rpc BeginDrain(BeginDrainRequest) returns (google.protobuf.Empty);",
            "LeaseScope scope = 2;",
            "string scope_id = 3;",
            "repeated ResourceRequirement requirements = 4;",
        )
        for scope in (
            "LEASE_SCOPE_SESSION = 1;",
            "LEASE_SCOPE_STREAM = 2;",
            "LEASE_SCOPE_TASK = 3;",
        ):
            self.assertIn(scope, self.read(PROTO / "common.proto"))
        self.assertIn("owner_instance_id", text)
        self.assertIn("owner_epoch", text)

    def test_directory_and_orchestrator_contract(self) -> None:
        """Session Directory 与 Orchestrator 契约（TEST-CT-003，FR-003/010）。

        Directory：断言 Create/Get/CompareAndSet/Purge RPC 与 SessionRecord
        关键字段（pipeline_spec、version、generation、session_lease_id、
        orchestrator_endpoint、avatar_endpoint、avatar_session_id、
        purge_after_unix_ms）；Orchestrator：断言 StartSession 携带
        PipelineSpec 与双端 binding、SessionEvents 双向流、StopSession，
        以及 TextInput/Interrupt/AvatarAction 命令字段。
        """
        directory = self.assert_proto(
            "session_directory.proto",
            "service SessionDirectoryService",
            "rpc CreateSession(SessionRecord) returns (SessionRecord);",
            "rpc GetSession(GetSessionRequest) returns (SessionRecord);",
            "rpc CompareAndSetSession(CompareAndSetSessionRequest) returns (SessionRecord);",
            "rpc PurgeSession(PurgeSessionRequest) returns (google.protobuf.Empty);",
            "PipelineSpec pipeline_spec = 3;",
            "uint64 version = 5;",
            "uint64 generation = 6;",
        )
        for field in (
            "session_lease_id",
            "orchestrator_endpoint",
            "avatar_endpoint",
            "avatar_session_id",
            "purge_after_unix_ms",
        ):
            self.assertIn(field, directory)
        self.assert_proto(
            "orchestrator.proto",
            "service OrchestratorService",
            "rpc StartSession(StartSessionRequest) returns (StartSessionResponse);",
            "rpc SessionEvents(stream OrchestratorCommand) returns (stream OrchestratorEvent);",
            "rpc StopSession(StopSessionRequest) returns (google.protobuf.Empty);",
            "PipelineSpec pipeline_spec = 3;",
            "ResourceBindings orchestrator_binding = 4;",
            "ResourceBindings avatar_binding = 5;",
            "TextInputCommand text_input = 3;",
            "InterruptCommand interrupt = 2;",
            "AvatarActionCommand avatar_action = 4;",
        )

    def test_model_and_avatar_services(self) -> None:
        """模型服务与 Avatar Worker 契约（TEST-CT-004/005/006/021/023）。

        断言 ASR 双向 Recognize 流与 Transcript/SpeechBoundary/revision
        （FR-004）；LLM Generate/Cancel 与 text_delta/usage/finish（FR-005）；
        TTS Synthesize/Cancel 与 synthesis_id/voice_id（FR-006）；
        Voice Conversion 双向 Convert 流与 voice_stream_id/profile_id/
        输入输出格式（FR-033）；Avatar CreateAvatarSession/NegotiateWebRtc/
        Drive/Close 与 AvatarAction 的 accepted/rejected/completed 事件
        （FR-035）。
        """
        self.assert_proto(
            "asr.proto",
            "service AsrService",
            "rpc Recognize(stream AsrStreamRequest) returns (stream AsrStreamEvent);",
            "message Transcript",
            "message SpeechBoundary",
            "uint64 revision = 3;",
        )
        self.assert_proto(
            "llm.proto",
            "service LlmService",
            "rpc Generate(GenerateRequest) returns (stream GenerateEvent);",
            "rpc Cancel(CancelGenerationRequest) returns (google.protobuf.Empty);",
            "string text_delta = 3;",
            "Usage usage = 4;",
            "Finish finish = 5;",
        )
        self.assert_proto(
            "tts.proto",
            "service TtsService",
            "rpc Synthesize(SynthesizeRequest) returns (stream AudioChunk);",
            "rpc Cancel(CancelSynthesisRequest) returns (google.protobuf.Empty);",
            "string synthesis_id = 2;",
            "string voice_id = 3;",
        )
        self.assert_proto(
            "voice_conversion.proto",
            "service VoiceConversionService",
            "rpc Convert(stream VoiceConversionRequest) returns (stream AudioChunk);",
            "string voice_stream_id = 2;",
            "string voice_conversion_profile_id = 3;",
            "AudioFormat input_format = 4;",
            "AudioFormat output_format = 5;",
        )
        self.assert_proto(
            "avatar.proto",
            "service AvatarWorkerService",
            (
                "rpc CreateAvatarSession(CreateAvatarSessionRequest) "
                "returns (CreateAvatarSessionResponse);"
            ),
            "rpc NegotiateWebRtc(NegotiateWebRtcRequest) returns (NegotiateWebRtcResponse);",
            "rpc Drive(stream AvatarDriveRequest) returns (stream AvatarDriveEvent);",
            "rpc CloseAvatarSession(CloseAvatarSessionRequest) returns (google.protobuf.Empty);",
            "PipelineSpec pipeline_spec = 4;",
            "AvatarAction action = 2;",
            "AvatarActionAccepted action_accepted = 3;",
            "AvatarActionRejected action_rejected = 4;",
            "AvatarActionCompleted action_completed = 5;",
        )

    def test_openapi_paths_events_and_error_envelope(self) -> None:
        """Gateway OpenAPI 路径、SSE 事件与错误封装（TEST-CT-001/013，FR-001/022）。

        断言 3.1.0 版本、四个 Session/WebRTC/事件路径、六个 operationId、
        text/event-stream 媒体类型、SSE 事件类型（TEXT_INPUT/INTERRUPT/
        AVATAR_ACTION）、允许的 Pipeline 组合扩展与错误封装
        （required: [error] 及全部错误码）；确认 call-authorizations 路径
        不存在（外部电话媒体能力未启用）。
        """
        text = self.read(OPENAPI)
        self.assertIn("openapi: 3.1.0", text)
        for path in (
            "/api/v1/sessions:",
            "/api/v1/sessions/{session_id}:",
            "/api/v1/sessions/{session_id}/webrtc/offer:",
            "/api/v1/sessions/{session_id}/events:",
        ):
            self.assertIn(path, text)
        for operation in (
            "operationId: createSession",
            "operationId: getSession",
            "operationId: deleteSession",
            "operationId: negotiateWebRtcOffer",
            "operationId: submitSessionEvent",
            "operationId: streamSessionEvents",
        ):
            self.assertIn(operation, text)
        self.assertIn("text/event-stream:", text)
        for event in ("TEXT_INPUT", "INTERRUPT", "AVATAR_ACTION"):
            self.assertIn(event, text)
        self.assertIn("x-avastack-allowed-combinations:", text)
        self.assertIn("required: [error]", text)
        for code in (
            "INVALID_REQUEST",
            "UNAUTHENTICATED",
            "PERMISSION_DENIED",
            "SESSION_NOT_FOUND",
            "SESSION_STATE_CONFLICT",
            "MODEL_NOT_SUPPORTED",
            "UNSUPPORTED_ACTION",
            "SESSION_CAPACITY_EXHAUSTED",
            "DEADLINE_EXCEEDED",
            "UPSTREAM_UNAVAILABLE",
            "LEASE_EXPIRED",
            "INTERNAL_ERROR",
        ):
            self.assertIn(code, text)
        self.assertNotIn("/api/v1/call-authorizations", text)

    def test_openapi_pipeline_and_action_boundaries(self) -> None:
        """OpenAPI 的 PipelineSpec 与 AvatarAction 边界（TEST-CT-020/023，FR-032/035）。

        PipelineSpec 必须包含四个模式字段与 required 校验；AvatarAction
        必须禁止额外属性（additionalProperties: false）且包含 action_id
        与 interrupt_policy；浏览器可提交的公共动作输入不得包含内部
        source 与 priority 字段（客户端禁止伪造来源/系统优先级）。
        """
        text = self.read(OPENAPI)
        pipeline = text[text.index("    PipelineSpec:") : text.index("    ClientCapabilities:")]
        for field in (
            "input_mode",
            "conversation_mode",
            "speech_output_mode",
            "motion_mode",
        ):
            self.assertIn(field, pipeline)
        self.assertIn("required:", pipeline)
        action = text[text.index("    AvatarAction:") : text.index("    InterruptEvent:")]
        self.assertIn("additionalProperties: false", action)
        self.assertIn("action_id", action)
        self.assertIn("interrupt_policy", action)
        # 公共动作输入不允许浏览器设置内部 source / priority（FR-035 客户端不可伪造）。
        # Public action input must not let a browser set internal source or priority.
        self.assertNotIn("source:", action)
        self.assertNotIn("priority:", action)

    def test_buf_and_generated_markers(self) -> None:
        """Buf 配置与生成产物标记（TEST-CT-001）。

        断言 buf.yaml / buf.gen.yaml 为 v2 配置并声明 python/grpc 生成插件；
        generated/python/README.md 声明“由生成器产生、禁止手改”，且关键
        生成模块（common_pb2、avatar_pb2_grpc）实际存在——保证契约源与
        生成基线一致（make api-generate 工作流）。
        """
        buf = self.read(API / "buf.yaml")
        gen = self.read(API / "buf.gen.yaml")
        self.assertIn("version: v2", buf)
        self.assertIn("path: proto", buf)
        self.assertIn("version: v2", gen)
        self.assertIn("buf.build/protocolbuffers/python", gen)
        self.assertIn("buf.build/grpc/python", gen)
        marker = self.read(ROOT / "generated" / "python" / "README.md")
        self.assertIn("generated from", marker)
        self.assertIn("never edit generated modules", marker)
        self.assertTrue((ROOT / "generated/python/avastack/v1/common_pb2.py").exists())
        self.assertTrue((ROOT / "generated/python/avastack/v1/avatar_pb2_grpc.py").exists())
        self.assertIn("make api-generate", marker)


if __name__ == "__main__":
    unittest.main()
