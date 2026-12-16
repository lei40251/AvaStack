# 模型服务客户端

[client.py](client.py) 中 Providers 封装 ASR、LLM、TTS 和整轮渲染请求，调用异常通过 ProviderError 传递。

按 [asr.py](asr.py) 的识别结果、[llm.py](llm.py) 的流式分句、[tts.py](tts.py) 的语音合成顺序阅读。[render.py](render.py) 处理待机画面和整轮渲染，[errors.py](errors.py) 定义服务异常。

ASR 输入为 16 kHz 单声道 S16LE，TTS 输出按配置采样率解释。详见 [服务接口](../../../docs/module-interfaces.md)。

[返回 Studio 模块索引](../README.md)
