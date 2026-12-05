#!/usr/bin/env bash
# 启用严格错误处理，模型检查失败时不启动识别进程
set -euo pipefail
# 启动前验证四组量化模型非空，避免推理进程在缺少资源时才失败
for folder in asr online vad punc; do
    test -s "/models/$folder/model_quant.onnx" || {
        echo "Missing FunASR model in /models/$folder" >&2
        exit 1
    }
done

# 把运行缓存放到可写临时目录，保持模型挂载只读
mkdir -p /tmp/funasr-cache
cd /workspace/FunASR/runtime
# 启动双遍 WebSocket ASR：离线、在线、VAD 与标点模型分别指定
# ITN、语言模型、热词和 TLS 参数使用原有空值，TLS 可由外部入口处理
# 监听容器所有网卡的 10095 端口，解码、IO、模型线程分别按原参数分配
exec websocket/build/bin/funasr-wss-server-2pass \
    --download-model-dir /tmp/funasr-cache \
    --model-dir /models/asr --online-model-dir /models/online \
    --vad-dir /models/vad --punc-dir /models/punc \
    --itn-dir '' --lm-dir '' --hotword '' --certfile '' --keyfile '' \
    --listen-ip 0.0.0.0 --port 10095 \
    --decoder-thread-num 4 --io-thread-num 2 --model-thread-num 1
