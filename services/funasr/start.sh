#!/usr/bin/env bash
set -euo pipefail
for folder in asr online vad punc; do
    test -s "/models/$folder/model_quant.onnx" || {
        echo "Missing FunASR model in /models/$folder" >&2
        exit 1
    }
done

mkdir -p /tmp/funasr-cache
cd /workspace/FunASR/runtime
exec websocket/build/bin/funasr-wss-server-2pass \
    --download-model-dir /tmp/funasr-cache \
    --model-dir /models/asr --online-model-dir /models/online \
    --vad-dir /models/vad --punc-dir /models/punc \
    --itn-dir '' --lm-dir '' --hotword '' --certfile '' --keyfile '' \
    --listen-ip 0.0.0.0 --port 10095 \
    --decoder-thread-num 4 --io-thread-num 2 --model-thread-num 1
