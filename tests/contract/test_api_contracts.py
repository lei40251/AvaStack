"""Dependency-free checks for the frozen M0 API contract.

These checks intentionally inspect the source artifacts rather than importing
generated protobuf modules. The repository may be bootstrapped on a machine
without Buf/protoc; generated package markers explicitly document that state.
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "api"
PROTO = API / "proto" / "xavatar" / "v1"
OPENAPI = API / "openapi" / "gateway-v1.yaml"


class ApiContractTests(unittest.TestCase):
    def read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def assert_proto(self, filename: str, *needles: str) -> str:
        path = PROTO / filename
        self.assertTrue(path.is_file(), f"missing API source: {path}")
        text = self.read(path)
        self.assertIn("package xavatar.v1;", text)
        for needle in needles:
            self.assertIn(needle, text, f"{filename} missing {needle!r}")
        return text

    def test_api_source_inventory_and_package(self) -> None:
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
            self.assertIn("package xavatar.v1;", self.read(path))

    def test_common_pipeline_action_generation_and_errors(self) -> None:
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
        self.assertIn("x-xavatar-allowed-combinations:", text)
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
        # Public action input must not let a browser set internal source or priority.
        self.assertNotIn("source:", action)
        self.assertNotIn("priority:", action)

    def test_buf_and_generated_markers(self) -> None:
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
        self.assertTrue((ROOT / "generated/python/xavatar/v1/common_pb2.py").exists())
        self.assertTrue((ROOT / "generated/python/xavatar/v1/avatar_pb2_grpc.py").exists())
        self.assertIn("make api-generate", marker)


if __name__ == "__main__":
    unittest.main()
