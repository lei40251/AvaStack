from __future__ import annotations

import hashlib
import json
from pathlib import Path

import grpc_tools
import yaml
from grpc_tools import protoc

ROOT = Path(__file__).parents[1]
PROTO_ROOT = ROOT / "api/proto"
PYTHON_OUT = ROOT / "generated/python"
TYPESCRIPT_OUT = ROOT / "generated/typescript"


def generate_python() -> None:
    proto_files = sorted((PROTO_ROOT / "xavatar/v1").glob("*.proto"))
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
    if result:
        raise SystemExit(f"protoc generation failed with status {result}")


def enum_union(schema: dict[str, object]) -> str:
    return " | ".join(json.dumps(item) for item in schema["enum"])


def generate_typescript() -> None:
    contract = yaml.safe_load((ROOT / "api/openapi/gateway-v1.yaml").read_text(encoding="utf-8"))
    schemas = contract["components"]["schemas"]
    pipeline = schemas["PipelineSpec"]["properties"]
    TYPESCRIPT_OUT.mkdir(parents=True, exist_ok=True)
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
    sources = sorted((ROOT / "api").rglob("*.proto")) + [ROOT / "api/openapi/gateway-v1.yaml"]
    manifest = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sources
    }
    (ROOT / "generated/manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    generate_python()
    generate_typescript()
    write_manifest()
    print("api-generate: Python gRPC stubs and TypeScript Gateway client generated")


if __name__ == "__main__":
    main()
