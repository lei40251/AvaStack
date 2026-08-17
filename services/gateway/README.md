# Gateway

The only browser-facing control plane. It authenticates callers, enforces
tenant and Pipeline policy, allocates Session resources, forwards SDP to the
bound Avatar Worker, exposes reconnectable SSE, and performs idempotent close.

It never transports continuous PCM/RTP/video and never loads model weights.

M1 accepts only `Authorization: Bearer dev-token` and maps it to `tenant-dev`.
That provider is rejected by production profiles.

