#!/usr/bin/env bash
set -euo pipefail

# Run the separate conversation Demo's FunASR 1.4.29 on loopback.
# Usage: bash start-direct-demo.sh <runtime directory> <port> [<compiled gate .so>]
# Build from this directory: g++ -std=c++17 -O2 -shared -fPIC -pthread vad_input_gate.cpp -ldl -o vad_input_gate.so
runtime=$(realpath -e -- "${1:?FunASR 1.4.29 runtime directory required}")
port=${2:?loopback port required}
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
models="$root/models/funasr"
export LD_LIBRARY_PATH="$runtime:$root/delivery/.build/funasr-runtime/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
if [[ $# -eq 3 ]]; then
    gate=$(realpath -e -- "$3")
    export LD_PRELOAD="$gate${LD_PRELOAD:+:$LD_PRELOAD}"
fi

exec "$runtime/funasr-wss-server-2pass" \
    --download-model-dir /tmp/xavatar-studio-direct-funasr \
    --model-dir "$models/asr" --online-model-dir "$models/online" \
    --vad-dir "$models/vad" --punc-dir "$models/punc" \
    --itn-dir '' --lm-dir '' --hotword '' --certfile '' --keyfile '' \
    --decoder-thread-num 4 --io-thread-num 2 --model-thread-num 1 \
    --listen-ip 127.0.0.1 --port "$port"
