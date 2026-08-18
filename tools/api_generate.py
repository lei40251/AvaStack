"""api-generate 代码生成工具（make api-generate 的入口）。

职责：
- 用 grpc_tools.protoc 从 api/proto/avastack/v1/*.proto 生成 Python gRPC 桩
  （写入 generated/python）；
- 从 api/openapi/gateway-v1.yaml 生成 TypeScript Gateway 客户端
  （写入 generated/typescript/gateway.ts）；
- 把全部契约源文件（*.proto + gateway-v1.yaml）的 SHA-256 写入
  generated/manifest.json，用于校验生成产物与源契约一致。

遵循“只改契约源、生成物不手改”的仓库规则（见 AGENTS.md）：
契约变更后必须重新运行本工具，而不是直接编辑 generated/ 下的文件。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import grpc_tools
import yaml
from grpc_tools import protoc

# 仓库根目录（本文件位于 tools/ 下）。
ROOT = Path(__file__).parents[1]
# 契约源与生成物路径：生成物统一落在 generated/ 下（只改源、勿手改生成物）。
PROTO_ROOT = ROOT / "api/proto"
PYTHON_OUT = ROOT / "generated/python"
TYPESCRIPT_OUT = ROOT / "generated/typescript"


def generate_python() -> None:
    """调用 protoc 生成 Python gRPC 桩（含 *_pb2 与 *_pb2_grpc）。"""
    # 按文件名排序保证生成顺序稳定（可复现产物）。
    proto_files = sorted((PROTO_ROOT / "avastack/v1").glob("*.proto"))
    # grpc_tools 自带 google/protobuf 的 include 路径，供 import 解析。
    google_include = Path(grpc_tools.__file__).parent / "_proto"
    PYTHON_OUT.mkdir(parents=True, exist_ok=True)
    result = protoc.main(
        [
            "grpc_tools.protoc",
            f"-I{PROTO_ROOT}",
            f"-I{google_include}",
            f"--python_out={PYTHON_OUT}",
            f"--grpc_python_out={PYTHON_OUT}",
            *[str(path.relative_to(PROTO_ROOT)) for path in proto_files],
        ]
    )
    # protoc 返回非零表示编译失败，直接以非零退出码终止 make 目标。
    if result:
        raise SystemExit(f"protoc generation failed with status {result}")


def enum_union(schema: dict[str, object]) -> str:
    """把 OpenAPI 枚举 schema 渲染为 TypeScript 联合类型字符串。

    参数：
        schema: 含 "enum" 键的 OpenAPI schema。
    返回：
        形如 "A" | "B" 的 TS 联合类型文本。
    """
    return " | ".join(json.dumps(item) for item in schema["enum"])


def generate_typescript() -> None:
    """从 gateway-v1.yaml 生成 TypeScript Gateway 客户端（gateway.ts）。"""
    contract = yaml.safe_load((ROOT / "api/openapi/gateway-v1.yaml").read_text(encoding="utf-8"))
    schemas = contract["components"]["schemas"]
    pipeline = schemas["PipelineSpec"]["properties"]
    TYPESCRIPT_OUT.mkdir(parents=True, exist_ok=True)
    # f-string 模板：首行固定注释声明“生成物，勿手改”；
    # 四个模式枚举的联合类型由 enum_union 从 YAML 动态渲染，
    # 其余接口定义与契约文件一一对应（含幂等键请求头）。
    source = f"""// Generated from api/openapi/gateway-v1.yaml. Do not edit.
export type InputMode = {enum_union(pipeline["input_mode"])};
export type ConversationMode = {enum_union(pipeline["conversation_mode"])};
export type SpeechOutputMode = {enum_union(pipeline["speech_output_mode"])};
export type MotionMode = {enum_union(pipeline["motion_mode"])};

export interface PipelineSpec {{
  input_mode: InputMode;
  conversation_mode: ConversationMode;
  speech_output_mode: SpeechOutputMode;
  motion_mode: MotionMode;
  voice_id?: string;
  voice_conversion_profile_id?: string;
}}

export interface ClientCapabilities {{
  webrtc?: boolean;
  video_codecs?: string[];
  audio_codecs?: string[];
}}

export interface CreateSessionRequest {{
  character_id: string;
  language?: string;
  source_type: "browser" | "service";
  pipeline: PipelineSpec;
  client_capabilities: ClientCapabilities;
}}

export interface MediaDescriptor {{
  transport: "aiortc-direct" | "livekit-room";
  offer_url?: string;
  ice_servers?: Array<{{ urls: string[]; username?: string; credential?: string }}>;
  ws_url?: string;
  room_name?: string;
  participant_token?: string;
  recording?: {{ enabled?: boolean }};
}}

export interface Avatar {{
  engine: string;
  capabilities: string[];
}}

export interface Session {{
  session_id: string;
  pipeline: PipelineSpec;
  status: "ALLOCATING" | "ALLOCATED" | "CONNECTING" | "ACTIVE" |
    "RECONNECTING" | "TERMINATING" | "TERMINATED" | "FAILED";
  generation: number;
  expires_at?: string;
  media: MediaDescriptor;
  avatar: Avatar;
}}

export class GatewayClient {{
  constructor(private readonly baseUrl: string, private readonly token: string) {{}}

  async createSession(request: CreateSessionRequest, idempotencyKey: string): Promise<Session> {{
    const response = await fetch(`${{this.baseUrl}}/api/v1/sessions`, {{
      method: "POST",
      headers: {{
        "Authorization": `Bearer ${{this.token}}`,
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey,
      }},
      body: JSON.stringify(request),
    }});
    if (!response.ok) throw await response.json();
    return response.json() as Promise<Session>;
  }}
}}
"""
    (TYPESCRIPT_OUT / "gateway.ts").write_text(source, encoding="utf-8")


def write_manifest() -> None:
    """把全部契约源文件的 SHA-256 摘要写入 generated/manifest.json。

    生成物一致性检查可据此判断契约源是否在生成后被改动。
    """
    sources = sorted((ROOT / "api").rglob("*.proto")) + [ROOT / "api/openapi/gateway-v1.yaml"]
    manifest = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sources
    }
    (ROOT / "generated/manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    """依次执行 Python 桩、TypeScript 客户端与 manifest 生成。"""
    generate_python()
    generate_typescript()
    write_manifest()
    print("api-generate: Python gRPC stubs and TypeScript Gateway client generated")


if __name__ == "__main__":
    main()
