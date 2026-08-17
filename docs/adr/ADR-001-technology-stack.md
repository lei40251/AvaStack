# ADR-001: Control-plane technology stack

Status: Accepted for M0/M1

## Decision

Use Python 3.12, FastAPI for the public Gateway, gRPC AsyncIO for internal RPC,
protobuf v3 for shared messages, and `uv` for reproducible Python dependency
management. Browser code is TypeScript but consumes a generated OpenAPI client.

## Consequences

The control plane has one language and one cancellation/deadline model. Gateway
does not carry continuous media. Blocking model code is forbidden on its event
loop. Model runtimes may use separately locked Python/CUDA environments in M2.

