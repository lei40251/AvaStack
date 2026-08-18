# ASR 服务 Mock 核心

本包包含 M1 脚本化 ASR 实现所使用的、与传输无关的确定性核心。`ScriptedASR`
消费 16 kHz、单声道、`PCM_S16LE` 的 20ms 帧，产出语音边界以及脚本化的
部分/最终转写。它刻意不提供 HTTP 或 gRPC 服务器，也不导入其它服务；后续适配器
可以将这些数据类映射到生成的 protobuf 消息。

生成器是基于拉取的（pull-based），因此不会创建无界队列。流可通过
`cancel(stream_id)` 取消；延迟发射会在延迟之后再次检查，已取消的流绝不会发出
迟到的事件。

该洁净室 M1 包内没有服务本地的 `uv.lock`。核心只使用 Python 标准库与共享的
`avastack_common` 错误类型，因此 Dockerfile 不做任何依赖下载或运行时安装。
