# Studio 服务端

在 services 目录运行 `python -m studio`。入口转到 [api/app.py](api/app.py)，运行参数集中在 [config.py](config.py)。根目录保留旧导入和启动入口。

## 按功能阅读

- [api](./api/README.md)　HTTP 与信令入口
- [session](./session/README.md)　会话与对话轮次
- [rtc](./rtc/README.md)　WebRTC 连接与传输
- [sip](./sip/README.md)　SIP 电话接入
- [media](./media/README.md)　公共媒体接口与播放
- [providers](./providers/README.md)　模型服务客户端
- [renderer](./renderer/README.md)　流式驱动与口型渲染
- [avatar](./avatar/README.md)　数字人素材管理
- [diagnostics](./diagnostics/README.md)　轮次诊断与统计
- [web](./web/README.md)　Demo 浏览器前端

## 从一轮对话入手

从 API 的 offer() 进入 Session.receive()，沿 Providers 跟踪识别、生成和合成。流式回复由 ReplyStream 组织音画配对，再由 StudioTrack.recv() 交给发送器。原声直驱跳过识别、生成和合成。

[模块接口与时序](../../docs/module-interfaces.md) · [测试说明](../../tests/README.md)
