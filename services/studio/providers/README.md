# 模型服务客户端

[client.py](client.py) 中 Providers 封装 ASR、LLM、TTS 和整轮渲染请求，调用异常通过 ProviderError 传递。

按 send_asr_pcm() → stream_recognize() → queue_reply_sentences() → synthesize_sentences() 阅读。ASR 输入为 16 kHz 单声道 S16LE，TTS 输出按配置采样率解释。详见 [服务接口](../../../docs/module-interfaces.md)。

[返回 Studio 模块索引](../README.md)
