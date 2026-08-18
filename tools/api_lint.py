"""api-lint 契约检查工具（make api-lint 的入口）。

职责：
- 校验 Gateway OpenAPI 契约（gateway-v1.yaml）：版本必须是 3.1.0、
  路径清单与冻结的 v1 契约一致、必需 schema 存在、不得暴露被禁止的字段/特性；
- 校验 proto 契约：proto 文件清单与预期一致，且全部文件能被 protoc 编译。

任何一项不满足即以非零退出码失败，防止契约漂移进入主线
（契约变更的验证要求见 AGENTS.md：make test-contract 与 make api-lint）。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import grpc_tools
import yaml
from grpc_tools import protoc

ROOT = Path(__file__).parents[1]
PROTO_ROOT = ROOT / "api/proto"
PROTO_FILES = sorted((PROTO_ROOT / "avastack/v1").glob("*.proto"))
# 冻结的 proto 文件清单：新增/删除契约文件都会导致 lint 失败。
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
# 冻结的 Gateway 路径清单（v1 公共 HTTP 面，不允许增删端点）。
EXPECTED_PATHS = {
    "/api/v1/sessions",
    "/api/v1/sessions/{session_id}",
    "/api/v1/sessions/{session_id}/webrtc/offer",
    "/api/v1/sessions/{session_id}/events",
    "/api/v1/sessions/{session_id}/participants/token",
}


def fail(message: str) -> None:
    """打印错误并终止进程（退出码 1）。

    参数：
        message: 失败原因描述，写入 stderr。
    """
    print(f"api-lint: {message}", file=sys.stderr)
    raise SystemExit(1)


def lint_openapi() -> None:
    """校验 Gateway OpenAPI 契约的结构、路径清单与禁止项。"""
    path = ROOT / "api/openapi/gateway-v1.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    # 契约固定使用 OpenAPI 3.1.0。
    if document.get("openapi") != "3.1.0":
        fail("Gateway contract must use OpenAPI 3.1.0")
    # 路径集合必须与冻结清单完全一致（不允许增删公共端点）。
    if set(document.get("paths", {})) != EXPECTED_PATHS:
        fail("Gateway path inventory differs from the frozen v1 contract")
    schemas = document.get("components", {}).get("schemas", {})
    # 公共响应/请求必须包含这些核心 schema。
    for required in ("PipelineSpec", "AvatarAction", "ErrorEnvelope", "Session"):
        if required not in schemas:
            fail(f"OpenAPI schema is missing {required}")
    source = path.read_text(encoding="utf-8")
    # 禁止项：media_policy / avatar_engine（按 Session 选实现，违反部署
    # 固定约束）与 call-authorizations（电话桥接入口）都不得出现在默认公共 API 面。
    for forbidden in ("media_policy", "avatar_engine", "/api/v1/call-authorizations"):
        if forbidden in source:
            fail(f"default public API exposes forbidden field/feature {forbidden}")


def compile_protobuf() -> None:
    """校验 proto 文件清单与可编译性（只生成描述符，不产出桩）。"""
    names = {path.name for path in PROTO_FILES}
    # 文件清单必须与预期完全一致（防新增/删除契约）。
    if names != EXPECTED_PROTOS:
        fail(
            f"protobuf inventory differs: expected={sorted(EXPECTED_PROTOS)} actual={sorted(names)}"
        )
    google_include = Path(grpc_tools.__file__).parent / "_proto"
    # 用临时描述符文件做一次“只编译不输出”的 protoc 调用。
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
    """依次执行 OpenAPI 与 protobuf 两项契约检查。"""
    lint_openapi()
    compile_protobuf()
    print("api-lint: OpenAPI inventory and protobuf compilation passed")


if __name__ == "__main__":
    main()
