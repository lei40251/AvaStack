# SIP 电话接入

[signaling.py](signaling.py) 通过 PJSUA2 处理呼叫和挂断。[media.py](media.py) 负责媒体协商及收发，与 WebRTC 复用 Session。

先读 SipCall 的回调和 select_media()，再跟踪 SipMedia 的资源释放。信令需要可选依赖 pjsua2，见 [SIP 接入说明](../../../docs/sip-plan.md)。

[返回 Studio 模块索引](../README.md)
