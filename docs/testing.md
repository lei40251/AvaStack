# 测试

在仓库根目录使用已安装 Studio 依赖的 Python 环境。固定输入在 `tests/fixtures/` 与 `services/studio/assets/`。

## 单元与协议回归

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=services:tests/unit python -m unittest discover -s tests/unit
```

SIP 的 PCMA RTP/SDES-SRTP 媒体回环由 `tests/unit/test_sip_media.py` 覆盖；带 PJSUA2 的完整 SIP 信令验收见 [SIP 接入](sip-plan.md)。

## 本机 29500 Demo

- **直驱**：用同一个 MP3 检查句首、停顿时的实际画面变化、回传声音与口型。看 `held_video_frames` 和 `longest_video_hold` 区分 RTP 出帧与重复画面。
- **对话**：WebRTC 与 SIP 均使用会话级 FunASR；用三轮示例检查每轮只提交一次，等上一轮播放结束才进入下一轮。用麦克风验证外放安静时无自我打断，插话时停止旧回复并保留句首。
- **切换**：断开直驱后进入对话，对比首轮和后续回复的播放连续性。

对运行中的 Studio 做直驱冒烟：

```bash
PYTHONPATH=services python tests/integration/smoke_direct.py http://127.0.0.1:29500
```

`tests/integration/verify_continuous_reply.py <INT8 XML> <头像目录>` 会启动独立的临时 Studio 和 Renderer，需要可达的 ASR、LLM 和 TTS，支持 `--loopback` 模拟外放。 `tests/integration/bench_wav2lip_direct.py` 使用同样的两个位置参数测实时渲染。 `tests/integration/smoke_demo.py` 面向 `legacy-ui` 的独立容器入口。

## 中文附和与打断识别

[Easy-Turn 选型与离线测试](easy-turn.md) 记录了同一批 100 条中文录音的量化、硬件和短音频对比。该实验独立于 Demo，尚未接入通话。

## 正式部署与弱网

- [RTP 收发审查和弱网基线](../tests/rtp-baseline.md) 提供固定录音的包级测试、隔离 Chrome 测试、复现命令和首轮结果。
- [第二阶段发送策略与对比](../tests/rtp-phase2.md) 记录视频分片节奏、重传控制、自动 FEC 的开销和 Chrome 恢复复测。
- [第三阶段 TWCC 与拥塞恢复](../tests/rtp-phase3.md) 对比三阶段固定样本及 H.264、VP8 动态限速下的码率、跳帧和冻结。
- `tests/integration/verify_production.py --base <Studio URL>` 使用固定 WAV 验证分句播放与 Opus LBRR。
- `tests/browser/` 包含 Chrome 弱网测试。恢复效果应结合 SDP、RTP 计数、实际媒体与 [诊断日志](trace-schema.md)。
- [历史联调记录](media-integration.md) 仅适用于其标明的环境和测试范围。

服务端首帧指标与浏览器实际播放延迟分开记录。涉及口型或停帧时，同时检查画面和音频。
