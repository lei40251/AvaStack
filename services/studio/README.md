# Studio 服务端

在 services 目录运行 `python -m studio`。入口转到 [api/app.py](api/app.py)，运行参数集中在 [config.py](config.py)。

## 构建与运行

统一 Docker Demo 的照片、视频制作及权重准备见[根目录说明](../../README.md#docker-头像制作)。从仓库根目录执行 `bash bin/demo prepare-avatar` 和 `bash bin/demo build wav2lip`，以便加载 Compose 中声明的生成脚本和 CPU PyTorch 构建上下文。

在仓库根目录执行以下命令构建 Studio 镜像。

~~~bash
docker build -f services/studio/docker/Dockerfile -t xavatar-studio/studio:0.1.1 services/studio
~~~

Demo 和离线构建分别使用 [Dockerfile.demo](docker/Dockerfile.demo) 和 [Dockerfile.offline](docker/Dockerfile.offline)，构建上下文均为本目录。离线构建还需提供 dependencies 上下文。

[基础依赖](requirements/base.txt) · [Windows SIP 依赖](requirements/sip-win.txt) · [项目快速启动](../../README.md#快速启动)

独立启动渲染器时，在 services 目录按用途选择命令。真实渲染器还需要 OpenVINO 等 Demo 依赖。

~~~bash
# 真实口型渲染，将示例路径替换为模型文件和头像目录
python -m studio.renderer.wav2lip_renderer model.xml avatar_dir
# 测试画面
python -m studio.renderer.pattern_renderer
~~~

## 按功能阅读

[源码学习指南](../../docs/studio.md) 按模块列出关键类、调用顺序与相关源码。

- [api](./api/)　HTTP 与信令入口
- [session](./session/)　会话与对话轮次
- [rtc](./rtc/)　WebRTC 连接与传输
- [sip](./sip/)　SIP 电话接入
- [media](./media/)　公共媒体接口与播放
- [providers](./providers/)　模型服务客户端
- [renderer](./renderer/)　流式驱动与口型渲染
- [avatar](./avatar/)　数字人素材管理
- [diagnostics](./diagnostics/)　轮次诊断与统计
- [web](./web/)　Demo 浏览器前端

## 从一轮对话入手

1. 从 [app.py](api/app.py) 的 create_app() 找到 /api/rtc，在 [webrtc.py](api/webrtc.py) 看 offer() 如何把媒体轨交给 Session。
2. 打开 [session.py](session/session.py) 看会话状态，再到 [audio_input.py](session/audio_input.py) 跟踪 receive() 如何把音频帧转成 PCM。
3. 在 [conversation.py](session/conversation.py) 找到 process_turn() 和 stream_reply()，对照 [模型客户端](providers/model_clients.py) 阅读识别、分句和合成。
4. 对照 [渲染协议](renderer/protocol.py) 和 [播放缓冲](media/playback.py)，跟踪 [StudioTrack](media/tracks.py) 如何取帧回传。原声直驱从 receive_direct() 跳过识别和合成。

[模块接口与时序](../../docs/module-interfaces.md) · [测试说明](../../docs/testing.md)
