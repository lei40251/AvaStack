# Voice Conversion Service Mock core

`ScriptedVoiceConversion` is a deterministic, transport-independent M1
streaming core.  It validates 16 kHz mono `PCM_S16LE` 20 ms input, applies a
small deterministic gain/marker transform with stateful 16→24 kHz resampling,
and emits 24 kHz mono 20 ms output with continuous sequence and sample
timebase.  The output remains distinguishable from the input even for silent
frames, which lets contract tests prove that the converted PCM is the driving
source.

Profiles, delay, and error injection are explicit.  Cancellation is checked
before and after delayed output; a cancelled stream never emits late PCM or
EOS.  The implementation is pull-based with one-frame look-ahead only, not an
unbounded queue.  It does not start HTTP/gRPC, import another service, or
download model assets.  There is no service-local `uv.lock` in this clean-room
M1 package.

