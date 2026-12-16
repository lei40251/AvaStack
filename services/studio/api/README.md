# HTTP 与信令入口

[app.py](app.py) 的 create_app() 注册路由，应用生命周期负责初始化模型客户端和会话管理器。

[avatar.py](avatar.py) 处理素材列表和上传，[diagnostics.py](diagnostics.py) 提供诊断查询与下载。

从 [webrtc.py](webrtc.py) 的 offer() 跟踪 SDP 协商、上行音轨回调和下行 StudioTrack 注册。静态页面来自 [web](../web/)，示例音频来自 assets。

[返回 Studio 模块索引](../README.md)
