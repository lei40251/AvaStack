# 流式驱动与口型渲染

[direct.py](direct.py) 中 DirectStream 处理原声直驱，[reply.py](reply.py) 中 ReplyStream 处理合成语音。两者把音频与返回的口型画面配对，供媒体轨读取。

[direct_renderer.py](direct_renderer.py) 提供测试画面，[wav2lip_renderer.py](wav2lip_renderer.py) 运行独立的 OpenVINO 渲染服务。原启动命令 python -m studio.wav2lip_renderer 仍可使用。

[返回 Studio 模块索引](../README.md)
