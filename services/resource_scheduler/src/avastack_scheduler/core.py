"""静态资源调度器核心：租约（lease）的分配、续租、释放与排空。

M1 使用 StaticScheduler：它不维护容量池，而是把配置中的服务名 -> 端点绑定直接
返回为租约绑定，同时保留与生产一致的 SESSION/STREAM/TASK 租约作用域与幂等语义
（FR-009 / FR-013）。租约在 asyncio.Lock 下串行管理，过期租约惰性回收。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from time import monotonic

from avastack_common.errors import AvaStackError, ErrorCode
from avastack_common.ids import uuid7


class Scope(StrEnum):
    """租约作用域：会话级、流级、任务级（决定 owner 判定方式）。"""

    SESSION = "SESSION"
    STREAM = "STREAM"
    TASK = "TASK"


@dataclass(frozen=True, slots=True, order=True)
class ResourceRequirement:
    """一次资源获取对某个服务（及可选模型）的需求。"""

    service: str
    model_id: str = "test"


@dataclass(frozen=True, slots=True)
class Lease:
    """一条资源租约：记录作用域、需求哈希、绑定端点与所有者身份。"""

    lease_id: str
    tenant_id: str
    scope: Scope
    scope_id: str
    requirement_hash: str
    bindings: dict[str, str]
    owner_instance_id: str
    owner_epoch: int
    expires_at: float


class StaticScheduler:
    """基于静态绑定的内存调度器：分配/续租/释放/排空，租约过期惰性回收。"""

    def __init__(
        self,
        bindings: dict[str, str],
        *,
        lease_ttl_seconds: float = 60.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """初始化：复制绑定表、设置 TTL 与时钟（可注入以测试），准备租约索引。"""
        self._bindings = dict(bindings)
        self._ttl = lease_ttl_seconds
        self._clock = clock
        self._leases: dict[str, Lease] = {}
        self._by_scope: dict[tuple[str, Scope, str], str] = {}
        self._lock = asyncio.Lock()
        self.draining = False

    async def acquire(
        self,
        *,
        tenant_id: str,
        scope: Scope,
        scope_id: str,
        requirements: tuple[ResourceRequirement, ...],
        owner_instance_id: str | None = None,
    ) -> Lease:
        """获取租约：同一 (tenant, scope, scope_id) 幂等返回既有租约。

        - SESSION 租约的 owner 由调度器根据编排器端点推导；STREAM/TASK 租约要求
          调用方显式提供 owner_instance_id（否则报 INVALID_ARGUMENT）。
        - 需求哈希不一致会报 ALREADY_EXISTS，防止同一作用域绑定到不同资源。
        """
        if not requirements:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "at least one resource is required")
        requirement_hash = self._hash_requirements(requirements)
        scope_key = (tenant_id, scope, scope_id)
        async with self._lock:
            self._discard_expired()
            if self.draining:
                raise AvaStackError(ErrorCode.UNAVAILABLE, "scheduler is draining", retryable=True)
            existing_id = self._by_scope.get(scope_key)
            if existing_id:
                existing = self._leases[existing_id]
                if existing.requirement_hash != requirement_hash:
                    raise AvaStackError(
                        ErrorCode.ALREADY_EXISTS,
                        "scope already has a lease with different requirements",
                    )
                return existing
            missing = [item.service for item in requirements if item.service not in self._bindings]
            if missing:
                raise AvaStackError(
                    ErrorCode.MODEL_NOT_SUPPORTED,
                    "static profile has no binding for requested service",
                    details={"services": missing},
                )
            selected = {item.service: self._bindings[item.service] for item in requirements}
            if scope is Scope.SESSION:
                selected_orc = selected.get("orchestrator")
                owner = owner_instance_id or self._instance_id(selected_orc or "")
            else:
                if not owner_instance_id:
                    raise AvaStackError(
                        ErrorCode.INVALID_ARGUMENT,
                        "STREAM/TASK leases require the actual caller owner",
                    )
                owner = owner_instance_id
            lease = Lease(
                lease_id=uuid7(),
                tenant_id=tenant_id,
                scope=scope,
                scope_id=scope_id,
                requirement_hash=requirement_hash,
                bindings=selected,
                owner_instance_id=owner,
                owner_epoch=1,
                expires_at=self._clock() + self._ttl,
            )
            self._leases[lease.lease_id] = lease
            self._by_scope[scope_key] = lease.lease_id
            return lease

    async def renew(self, lease_id: str, *, owner_instance_id: str, owner_epoch: int) -> Lease:
        """续租：校验 owner 身份后延长过期时间（防止非所有者续租）。"""
        async with self._lock:
            self._discard_expired()
            lease = self._leases.get(lease_id)
            if lease is None:
                raise AvaStackError(ErrorCode.NOT_FOUND, "lease not found")
            if (owner_instance_id, owner_epoch) != (lease.owner_instance_id, lease.owner_epoch):
                raise AvaStackError(ErrorCode.PERMISSION_DENIED, "lease owner does not match")
            renewed = replace(lease, expires_at=self._clock() + self._ttl)
            self._leases[lease_id] = renewed
            return renewed

    async def release(self, lease_id: str) -> bool:
        """释放租约（幂等）：按 lease_id 删除并清理作用域索引。"""
        async with self._lock:
            lease = self._leases.pop(lease_id, None)
            if lease is None:
                return False
            self._by_scope.pop((lease.tenant_id, lease.scope, lease.scope_id), None)
            return True

    async def begin_drain(self) -> None:
        """开始排空：置位 draining，之后新的 acquire 会被拒绝。"""
        async with self._lock:
            self.draining = True

    def _discard_expired(self) -> None:
        """惰性回收：删除所有已过期租约及其作用域索引。"""
        now = self._clock()
        for lease_id, lease in tuple(self._leases.items()):
            if lease.expires_at <= now:
                self._leases.pop(lease_id, None)
                self._by_scope.pop((lease.tenant_id, lease.scope, lease.scope_id), None)

    @staticmethod
    def _hash_requirements(requirements: tuple[ResourceRequirement, ...]) -> str:
        """对资源需求做规范化的 SHA256 哈希（排序后序列化），用于幂等比对。"""
        raw = json.dumps(
            [(item.service, item.model_id) for item in sorted(requirements)],
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    def _instance_id(endpoint: str) -> str:
        """从端点推导稳定的实例 ID（M1 用 static- 前缀，端口冒号替换为连字符）。"""
        return f"static-{endpoint.replace(':', '-')}"