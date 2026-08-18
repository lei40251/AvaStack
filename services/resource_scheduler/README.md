# 资源调度器（Resource Scheduler）

负责容量注册、静态/动态资源选择、租约（lease）、排空（draining）以及唯一所有者
的续租。它绝不传输模型或媒体负载。

M1 使用 `StaticScheduler`，在保持与生产相同的 SESSION/STREAM/TASK 租约与幂等
语义的前提下返回配置中的端点。
