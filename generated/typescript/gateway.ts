// Generated from api/openapi/gateway-v1.yaml. Do not edit.
export type InputMode = "live_audio" | "text" | "external_audio";
export type ConversationMode = "bypass" | "llm_chat";
export type SpeechOutputMode = "passthrough" | "voice_conversion" | "tts";
export type MotionMode = "manual" | "audio_reactive" | "text_semantic" | "hybrid";

export interface PipelineSpec {
  input_mode: InputMode;
  conversation_mode: ConversationMode;
  speech_output_mode: SpeechOutputMode;
  motion_mode: MotionMode;
  voice_id?: string;
  voice_conversion_profile_id?: string;
}

export interface ClientCapabilities {
  webrtc?: boolean;
  video_codecs?: string[];
  audio_codecs?: string[];
}

export interface CreateSessionRequest {
  character_id: string;
  language?: string;
  source_type: "browser" | "service";
  pipeline: PipelineSpec;
  client_capabilities: ClientCapabilities;
}

export interface MediaDescriptor {
  transport: "aiortc-direct" | "livekit-room";
  offer_url?: string;
  ice_servers?: Array<{ urls: string[]; username?: string; credential?: string }>;
  ws_url?: string;
  room_name?: string;
  participant_token?: string;
  recording?: { enabled?: boolean };
}

export interface Avatar {
  engine: string;
  capabilities: string[];
}

export interface Session {
  session_id: string;
  pipeline: PipelineSpec;
  status: "ALLOCATING" | "ALLOCATED" | "CONNECTING" | "ACTIVE" |
    "RECONNECTING" | "TERMINATING" | "TERMINATED" | "FAILED";
  generation: number;
  expires_at?: string;
  media: MediaDescriptor;
  avatar: Avatar;
}

export class GatewayClient {
  constructor(private readonly baseUrl: string, private readonly token: string) {}

  async createSession(request: CreateSessionRequest, idempotencyKey: string): Promise<Session> {
    const response = await fetch(`${this.baseUrl}/api/v1/sessions`, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${this.token}`,
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify(request),
    });
    if (!response.ok) throw await response.json();
    return response.json() as Promise<Session>;
  }
}
