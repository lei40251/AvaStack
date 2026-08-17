# TTS Service Mock core

`ToneTTS` is a deterministic, transport-independent M1 TTS core.  It emits
finite 24 kHz mono `PCM_S16LE` 20 ms chunks containing a configurable tone;
the waveform is generated without external libraries so tests can verify
format, sequence, sample timebase and reproducibility.  The final data chunk
has `end_of_stream=True`, and cancellation/error paths never emit a late EOS
or late PCM chunk.

The implementation is pull-based and has no HTTP/gRPC startup or unbounded
queue.  A future adapter can map the dataclasses to the generated protobuf
contract.  There is no service-local `uv.lock` in this clean-room M1 package;
the Dockerfile performs no dependency install or network download.

