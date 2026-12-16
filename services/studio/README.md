# Studio 服务端

在 services 目录运行 `python -m studio`。入口转到 [api/app.py](api/app.py)，运行参数集中在 [config.py](config.py)。

## 构建与运行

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
python -m studio.renderer.direct_renderer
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

从 API 的 offer() 进入 Session.receive()，沿 Providers 跟踪识别、生成和合成。流式回复由 ReplyStream 组织音画配对，再由 StudioTrack.recv() 交给发送器。原声直驱跳过识别、生成和合成。

[模块接口与时序](../../docs/module-interfaces.md) · [测试说明](../../docs/testing.md)
