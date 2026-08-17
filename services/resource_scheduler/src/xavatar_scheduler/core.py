from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from time import monotonic

from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.ids import uuid7


class Scope(StrEnum):
    SESSION = "SESSION"
    STREAM = "STREAM"
    TASK = "TASK"


@dataclass(frozen=True, slots=True, order=True)
class ResourceRequirement:
    service: str
    model_id: str = "test"


@dataclass(frozen=True, slots=True)
class Lease:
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
    def __init__(
        self,
        bindings: dict[str, str],
        *,
        lease_ttl_seconds: float = 60.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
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
        if not requirements:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "at least one resource is required")
        requirement_hash = self._hash_requirements(requirements)
        scope_key = (tenant_id, scope, scope_id)
        async with self._lock:
            self._discard_expired()
            if self.draining:
                raise XAvatarError(ErrorCode.UNAVAILABLE, "scheduler is draining", retryable=True)
            existing_id = self._by_scope.get(scope_key)
            if existing_id:
                existing = self._leases[existing_id]
                if existing.requirement_hash != requirement_hash:
                    raise XAvatarError(
                        ErrorCode.ALREADY_EXISTS,
                        "scope already has a lease with different requirements",
                    )
                return existing
            missing = [item.service for item in requirements if item.service not in self._bindings]
            if missing:
                raise XAvatarError(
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
                    raise XAvatarError(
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
        async with self._lock:
            self._discard_expired()
            lease = self._leases.get(lease_id)
            if lease is None:
                raise XAvatarError(ErrorCode.NOT_FOUND, "lease not found")
            if (owner_instance_id, owner_epoch) != (lease.owner_instance_id, lease.owner_epoch):
                raise XAvatarError(ErrorCode.PERMISSION_DENIED, "lease owner does not match")
            renewed = replace(lease, expires_at=self._clock() + self._ttl)
            self._leases[lease_id] = renewed
            return renewed

    async def release(self, lease_id: str) -> bool:
        async with self._lock:
            lease = self._leases.pop(lease_id, None)
            if lease is None:
                return False
            self._by_scope.pop((lease.tenant_id, lease.scope, lease.scope_id), None)
            return True

    async def begin_drain(self) -> None:
        async with self._lock:
            self.draining = True

    def _discard_expired(self) -> None:
        now = self._clock()
        for lease_id, lease in tuple(self._leases.items()):
            if lease.expires_at <= now:
                self._leases.pop(lease_id, None)
                self._by_scope.pop((lease.tenant_id, lease.scope, lease.scope_id), None)

    @staticmethod
    def _hash_requirements(requirements: tuple[ResourceRequirement, ...]) -> str:
        raw = json.dumps(
            [(item.service, item.model_id) for item in sorted(requirements)],
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    def _instance_id(endpoint: str) -> str:
        return f"static-{endpoint.replace(':', '-')}"
