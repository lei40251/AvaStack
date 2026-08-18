"""资源调度器（Resource Scheduler）服务包。

导出静态调度器的核心类型：StaticScheduler 实现基于配置绑定的租约分配/续租/释放，
Lease/ResourceRequirement/Scope 描述租约、资源需求与租约作用域。
"""

from .core import Lease, ResourceRequirement, Scope, StaticScheduler

__all__ = ["Lease", "ResourceRequirement", "Scope", "StaticScheduler"]