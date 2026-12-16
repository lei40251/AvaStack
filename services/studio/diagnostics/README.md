# 轮次诊断与统计

[trace.py](trace.py) 中 Trace 记录识别、生成、合成、渲染与媒体事件。[statistics.py](statistics.py) 中的 rtp_delta() 对比前后两次 RTP 快照。

定位延迟时对照 [诊断字段](../../../docs/trace-schema.md) 查看各阶段时间。服务端首帧时间不代表浏览器实际播放时间。

[返回 Studio 模块索引](../README.md)
