# 网关（Gateway）

唯一面向浏览器的控制平面。它负责验证调用方身份、执行租户与 Pipeline 策略、
分配 Session 资源、将 SDP 转发给绑定的数字人 Worker、暴露可重连的 SSE，并执行
幂等的关闭流程。

它绝不传输连续的 PCM/RTP/视频，也绝不加载模型权重。

M1 阶段只接受 `Authorization: Bearer dev-token` 并将其映射为 `tenant-dev`。
该提供方会被生产配置拒绝。
