# ASR Service Mock core

This package contains the deterministic, transport-independent core used by
the M1 scripted ASR implementation.  `ScriptedASR` consumes 16 kHz,
mono, `PCM_S16LE` 20 ms frames and produces speech boundaries plus scripted
partial/final transcripts.  It intentionally has no HTTP or gRPC server and
does not import another service; a later adapter can map these dataclasses to
the generated protobuf messages.

The generator is pull-based, so it does not create an unbounded queue.  A
stream can be cancelled by `cancel(stream_id)`, delayed emissions are checked
again after the delay, and a cancelled stream never emits a late event.

There is no service-local `uv.lock` in this clean-room M1 package.  The core
uses only Python's standard library and the shared `xavatar_common` error
type, so the Dockerfile performs no dependency download or runtime install.

