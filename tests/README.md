# 测试

- `unit/`：媒体协议、恢复、诊断及部署命令回归
- `browser/`：真实 Chrome 的弱网比较与恢复证据核对
- `integration/`：完整 ASR → LLM → TTS → WebRTC 会话测试
- `fixtures/`：测试输入素材，不放测试结果

## 单元与协议回归

本机协议回归从仓库根目录执行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=services:tests/unit .venv/bin/python -m unittest test_rtp_repair test_opus_receive test_pcma_receive test_uplink_loss test_media_resilience.MediaNegotiationTests test_rtc_diagnostics
```

## Demo 完整会话

以下 Compose 冒烟脚本使用 `legacy-ui` profile 下的独立入口。统一入口 `29500` 的验证使用 `integration/verify_continuous_reply.py`，可按会话选择语音引擎。

```bash
docker run --rm --network xavatar-studio-demo_default -v "$PWD/tests:/tests:ro" --entrypoint python xavatar-studio/studio:0.1.2-demo /tests/integration/smoke_demo.py --service melo
```

`--service` 可选 `melo`、`moss`、`kokoro`；`--input` 指定 WAV，`--output` 可指定另行挂载的可写结果路径，默认只输出结果

## 正式部署的分句与 FEC 验证

`integration/verify_production.py` 使用固定 WAV 经真实 WebRTC 连接正式服务，默认三轮；检查实际分句执行路径、收到回复媒体、SDP 中的 Opus FEC 和线路包内真实 LBRR 冗余，不主动注入丢包，也不开启服务端抓包。该脚本会真实调用模型并创建测试会话，仅在需要重新测量时执行。

以本机独立 Qwen 的 29401 入口为例，从项目根目录运行，镜像需包含当前 Studio 源码：

```bash
mkdir -p .local/verification
docker run --rm --network host -e PYTHONPATH=/app -v "$PWD/tests:/tests:ro" -v "$PWD/.local/verification:/results" --entrypoint python xavatar-studio/studio:0.1.1 /tests/integration/verify_production.py --base http://127.0.0.1:29401 --rounds 3
```

需要 Docker host 网络支持，且该网络中可访问正式入口。`--input` 可指定测试容器内的单声道 16 位 WAV；默认输入为 `/tests/fixtures/smoke-input.wav`，`--output` 默认 `/results/production-verification.json`，对应宿主机 `.local/verification/production-verification.json`。报告含会话和轮次 ID、阶段事件、媒体帧计数及 LBRR 计数。

指标是最后有声帧到服务端首个回复音频帧，不等于浏览器实际出声时间；检查 FEC 已生成不等于验证其丢包恢复率。已完成的三轮结果、模型限制和运行配置见 [本机正式部署验证记录](../README.md#本机正式部署验证记录2026-12-05)，无需为查阅文档重复运行。

## 浏览器弱网测试

浏览器测试保留 `.local/weaknet/browser-input.wav` 和 `speech.pcm` 作为输入，旧会话和结果可清理，验证脚本读取本轮重新生成的抓包

## 接口文档与真实交互核对

[2026-12-06联调记录](../docs/media-integration.md) 区分现有正式入口验证与一次性当前源码Studio观察实例，覆盖三种TTS、自动/手动分轮及诊断导出。原始结果在本机 .local/media-audit/full-media-verification.json；不表示Renderer、公网TURN或真实扬声器延迟已验证。
