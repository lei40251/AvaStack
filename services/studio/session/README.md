# 会话与对话轮次

[manager.py](manager.py) 的 SessionManager 管理并发上限、创建与回收。[session.py](session.py) 中 Session 对应一次连接，[turn.py](turn.py) 中 Turn 对应一轮对话。

从 [input.py](input.py) 的 receive() 跟踪音频输入，再读 [conversation.py](conversation.py) 的 on_asr_segment()、process() 和 stream_reply()。插话看 interrupt_reply()，断开看 close()。原声直驱走 receive_direct()。

[返回 Studio 模块索引](../README.md)
