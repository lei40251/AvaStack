# ADR-007: Development Valkey host port

Status: Accepted for Windows + WSL development

## Decision

Publish the development Valkey container's standard port `6379` on WSL/Windows
loopback port `16379`. Both development profiles use
`redis://127.0.0.1:16379/0`; container and production-facing Redis contracts
remain on `6379`.

## Rationale

Docker Desktop can encounter Windows-side software or reserved forwarding on
the common host port `6379` even when WSL reports no listener. A project-owned
high port avoids changing or terminating unrelated host services. The Doctor
checks the selected port before startup, and services consume the URL from the
profile rather than assuming a port.
