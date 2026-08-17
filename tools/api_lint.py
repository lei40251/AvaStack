from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import grpc_tools
import yaml
from grpc_tools import protoc

ROOT = Path(__file__).parents[1]
PROTO_ROOT = ROOT / "api/proto"
PROTO_FILES = sorted((PROTO_ROOT / "xavatar/v1").glob("*.proto"))
EXPECTED_PROTOS = {
    "asr.proto",
    "avatar.proto",
    "common.proto",
    "llm.proto",
    "orchestrator.proto",
    "scheduler.proto",
    "session_directory.proto",
    "tts.proto",
    "voice_conversion.proto",
}
EXPECTED_PATHS = {
    "/api/v1/sessions",
    "/api/v1/sessions/{session_id}",
    "/api/v1/sessions/{session_id}/webrtc/offer",
    "/api/v1/sessions/{session_id}/events",
    "/api/v1/sessions/{session_id}/participants/token",
}


def fail(message: str) -> None:
    print(f"api-lint: {message}", file=sys.stderr)
    raise SystemExit(1)


def lint_openapi() -> None:
    path = ROOT / "api/openapi/gateway-v1.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if document.get("openapi") != "3.1.0":
        fail("Gateway contract must use OpenAPI 3.1.0")
    if set(document.get("paths", {})) != EXPECTED_PATHS:
        fail("Gateway path inventory differs from the frozen v1 contract")
    schemas = document.get("components", {}).get("schemas", {})
    for required in ("PipelineSpec", "AvatarAction", "ErrorEnvelope", "Session"):
        if required not in schemas:
            fail(f"OpenAPI schema is missing {required}")
    source = path.read_text(encoding="utf-8")
    for forbidden in ("media_policy", "avatar_engine", "/api/v1/call-authorizations"):
        if forbidden in source:
            fail(f"default public API exposes forbidden field/feature {forbidden}")


def compile_protobuf() -> None:
    names = {path.name for path in PROTO_FILES}
    if names != EXPECTED_PROTOS:
        fail(
            f"protobuf inventory differs: expected={sorted(EXPECTED_PROTOS)} actual={sorted(names)}"
        )
    google_include = Path(grpc_tools.__file__).parent / "_proto"
    with tempfile.NamedTemporaryFile(suffix=".pb") as descriptor:
        result = protoc.main(
            [
                "grpc_tools.protoc",
                f"-I{PROTO_ROOT}",
                f"-I{google_include}",
                f"--descriptor_set_out={descriptor.name}",
                "--include_imports",
                *[str(path.relative_to(PROTO_ROOT)) for path in PROTO_FILES],
            ]
        )
    if result:
        fail(f"protoc compilation failed with status {result}")


def main() -> None:
    lint_openapi()
    compile_protobuf()
    print("api-lint: OpenAPI inventory and protobuf compilation passed")


if __name__ == "__main__":
    main()
