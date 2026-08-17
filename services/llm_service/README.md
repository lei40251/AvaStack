# LLM Service Mock core

`ScriptedLLM` is a deterministic, transport-independent streaming generator
for M1.  It emits a configured sequence of text deltas followed by exactly
one finish event, with monotonically increasing event sequence numbers.  The
stream has explicit cancellation and optional delay/error injection; a
cancelled generation cannot publish a late delta or finish.

The package does not start an HTTP/gRPC server and does not import another
service.  A later adapter can translate the dataclasses to the generated
protobuf contract.  There is no service-local `uv.lock` in this clean-room
M1 package.  The core uses only Python's standard library and the shared
`xavatar_common` error type, and the Dockerfile performs no package download.

