from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, replace
from enum import StrEnum
from time import time

from redis.asyncio import Redis
from redis.exceptions import WatchError
from xavatar_common.errors import ErrorCode, XAvatarError
from xavatar_common.pipeline import PipelineSpec


class SessionStatus(StrEnum):
    CREATING = "CREATING"
    ACTIVE = "ACTIVE"
    RECONNECTING = "RECONNECTING"
    TERMINATING = "TERMINATING"
    TERMINATED = "TERMINATED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class SessionRecord:
    session_id: str
    tenant_id: str
    pipeline: PipelineSpec
    status: SessionStatus
    generation: int
    version: int
    orchestrator_endpoint: str
    avatar_endpoint: str
    lease_id: str
    avatar_session_id: str | None = None
    controller_identity: str | None = None
    controller_version: int = 1
    purge_after_unix_ms: int | None = None
    error_code: str | None = None
    character_id: str = "test-character"
    created_at_unix_ms: int = 0
    updated_at_unix_ms: int = 0
    expires_at_unix_ms: int = 0


class MemoryDirectory:
    def __init__(self) -> None:
        self._records: dict[str, SessionRecord] = {}
        self._lock = asyncio.Lock()

    async def create(self, record: SessionRecord) -> SessionRecord:
        async with self._lock:
            if record.session_id in self._records:
                existing = self._records[record.session_id]
                if existing.tenant_id == record.tenant_id and existing.pipeline == record.pipeline:
                    return existing
                raise XAvatarError(ErrorCode.ALREADY_EXISTS, "session_id already exists")
            if record.version != 1 or record.generation != 1:
                raise XAvatarError(
                    ErrorCode.INVALID_ARGUMENT, "new Session must start at version/generation 1"
                )
            self._records[record.session_id] = record
            return record

    async def get(self, session_id: str, *, tenant_id: str | None = None) -> SessionRecord:
        async with self._lock:
            record = self._records.get(session_id)
            if record is None or (tenant_id is not None and record.tenant_id != tenant_id):
                raise XAvatarError(ErrorCode.NOT_FOUND, "session not found")
            return record

    async def compare_and_set(
        self,
        session_id: str,
        *,
        expected_version: int,
        status: SessionStatus | None = None,
        generation: int | None = None,
        avatar_session_id: str | None = None,
        error_code: str | None = None,
        purge_after_unix_ms: int | None = None,
    ) -> SessionRecord:
        async with self._lock:
            current = self._records.get(session_id)
            if current is None:
                raise XAvatarError(ErrorCode.NOT_FOUND, "session not found")
            if current.version != expected_version:
                raise XAvatarError(ErrorCode.VERSION_CONFLICT, "SessionRecord version conflict")
            updated = replace(
                current,
                status=current.status if status is None else status,
                generation=current.generation if generation is None else generation,
                avatar_session_id=(
                    current.avatar_session_id if avatar_session_id is None else avatar_session_id
                ),
                error_code=current.error_code if error_code is None else error_code,
                purge_after_unix_ms=(
                    current.purge_after_unix_ms
                    if purge_after_unix_ms is None
                    else purge_after_unix_ms
                ),
                version=current.version + 1,
                updated_at_unix_ms=int(time() * 1000),
            )
            self._records[session_id] = updated
            return updated

    async def terminate(self, session_id: str, *, expected_version: int) -> SessionRecord:
        current = await self.get(session_id)
        if current.status is SessionStatus.TERMINATED:
            return current
        if current.status is not SessionStatus.TERMINATING:
            current = await self.compare_and_set(
                session_id,
                expected_version=expected_version,
                status=SessionStatus.TERMINATING,
            )
        return await self.compare_and_set(
            session_id,
            expected_version=current.version,
            status=SessionStatus.TERMINATED,
            purge_after_unix_ms=int(time() * 1000) + 86_400_000,
        )

    async def purge(
        self,
        session_id: str,
        *,
        expected_version: int,
        now_unix_ms: int,
        authorized_reaper: bool,
    ) -> bool:
        async with self._lock:
            if not authorized_reaper:
                raise XAvatarError(ErrorCode.PERMISSION_DENIED, "only Reaper may purge")
            current = self._records.get(session_id)
            if current is None:
                return False
            if current.version != expected_version:
                raise XAvatarError(ErrorCode.VERSION_CONFLICT, "SessionRecord version conflict")
            if current.status is not SessionStatus.TERMINATED:
                raise XAvatarError(ErrorCode.FAILED_PRECONDITION, "Session is not terminated")
            if current.purge_after_unix_ms is None or now_unix_ms < current.purge_after_unix_ms:
                raise XAvatarError(
                    ErrorCode.FAILED_PRECONDITION, "retention period has not elapsed"
                )
            del self._records[session_id]
            return True


def encode_record(record: SessionRecord) -> str:
    payload = {
        "session_id": record.session_id,
        "tenant_id": record.tenant_id,
        "pipeline": record.pipeline.model_dump(mode="json"),
        "status": record.status.value,
        "generation": record.generation,
        "version": record.version,
        "orchestrator_endpoint": record.orchestrator_endpoint,
        "avatar_endpoint": record.avatar_endpoint,
        "lease_id": record.lease_id,
        "avatar_session_id": record.avatar_session_id,
        "controller_identity": record.controller_identity,
        "controller_version": record.controller_version,
        "purge_after_unix_ms": record.purge_after_unix_ms,
        "error_code": record.error_code,
        "character_id": record.character_id,
        "created_at_unix_ms": record.created_at_unix_ms,
        "updated_at_unix_ms": record.updated_at_unix_ms,
        "expires_at_unix_ms": record.expires_at_unix_ms,
    }
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def decode_record(payload: str | bytes) -> SessionRecord:
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    value = json.loads(payload)
    value["pipeline"] = PipelineSpec.model_validate(value["pipeline"])
    value["status"] = SessionStatus(value["status"])
    return SessionRecord(**value)


class RedisDirectory:
    """Redis-backed Directory with optimistic CAS and tombstone retention."""

    def __init__(self, client: Redis, *, key_prefix: str = "xavatar:v1:session:") -> None:
        self.client = client
        self.key_prefix = key_prefix

    def _key(self, session_id: str) -> str:
        return f"{self.key_prefix}{session_id}"

    async def create(self, record: SessionRecord) -> SessionRecord:
        if record.version != 1 or record.generation != 1:
            raise XAvatarError(
                ErrorCode.INVALID_ARGUMENT, "new Session must start at version/generation 1"
            )
        key = self._key(record.session_id)
        created = await self.client.set(key, encode_record(record), nx=True)
        if created:
            return record
        existing = await self.get(record.session_id)
        if existing.tenant_id == record.tenant_id and existing.pipeline == record.pipeline:
            return existing
        raise XAvatarError(ErrorCode.ALREADY_EXISTS, "session_id already exists")

    async def get(self, session_id: str, *, tenant_id: str | None = None) -> SessionRecord:
        payload = await self.client.get(self._key(session_id))
        if payload is None:
            raise XAvatarError(ErrorCode.NOT_FOUND, "session not found")
        record = decode_record(payload)
        if tenant_id is not None and record.tenant_id != tenant_id:
            raise XAvatarError(ErrorCode.NOT_FOUND, "session not found")
        return record

    async def compare_and_set(
        self,
        session_id: str,
        *,
        expected_version: int,
        status: SessionStatus | None = None,
        generation: int | None = None,
        avatar_session_id: str | None = None,
        error_code: str | None = None,
        purge_after_unix_ms: int | None = None,
    ) -> SessionRecord:
        key = self._key(session_id)
        async with self.client.pipeline(transaction=True) as pipe:
            try:
                await pipe.watch(key)
                payload = await pipe.get(key)
                if payload is None:
                    raise XAvatarError(ErrorCode.NOT_FOUND, "session not found")
                current = decode_record(payload)
                if current.version != expected_version:
                    raise XAvatarError(ErrorCode.VERSION_CONFLICT, "SessionRecord version conflict")
                updated = replace(
                    current,
                    status=current.status if status is None else status,
                    generation=current.generation if generation is None else generation,
                    avatar_session_id=(
                        current.avatar_session_id
                        if avatar_session_id is None
                        else avatar_session_id
                    ),
                    error_code=current.error_code if error_code is None else error_code,
                    purge_after_unix_ms=(
                        current.purge_after_unix_ms
                        if purge_after_unix_ms is None
                        else purge_after_unix_ms
                    ),
                    version=current.version + 1,
                    updated_at_unix_ms=int(time() * 1000),
                )
                pipe.multi()
                pipe.set(key, encode_record(updated))
                await pipe.execute()
                return updated
            except WatchError as error:
                raise XAvatarError(
                    ErrorCode.VERSION_CONFLICT, "SessionRecord version conflict"
                ) from error

    async def terminate(self, session_id: str, *, expected_version: int) -> SessionRecord:
        current = await self.get(session_id)
        if current.status is SessionStatus.TERMINATED:
            return current
        if current.status is not SessionStatus.TERMINATING:
            current = await self.compare_and_set(
                session_id,
                expected_version=expected_version,
                status=SessionStatus.TERMINATING,
            )
        return await self.compare_and_set(
            session_id,
            expected_version=current.version,
            status=SessionStatus.TERMINATED,
            purge_after_unix_ms=int(time() * 1000) + 86_400_000,
        )

    async def purge(
        self,
        session_id: str,
        *,
        expected_version: int,
        now_unix_ms: int,
        authorized_reaper: bool,
    ) -> bool:
        if not authorized_reaper:
            raise XAvatarError(ErrorCode.PERMISSION_DENIED, "only Reaper may purge")
        key = self._key(session_id)
        async with self.client.pipeline(transaction=True) as pipe:
            try:
                await pipe.watch(key)
                payload = await pipe.get(key)
                if payload is None:
                    return False
                current = decode_record(payload)
                if current.version != expected_version:
                    raise XAvatarError(ErrorCode.VERSION_CONFLICT, "SessionRecord version conflict")
                if current.status is not SessionStatus.TERMINATED:
                    raise XAvatarError(ErrorCode.FAILED_PRECONDITION, "Session is not terminated")
                if current.purge_after_unix_ms is None or now_unix_ms < current.purge_after_unix_ms:
                    raise XAvatarError(
                        ErrorCode.FAILED_PRECONDITION, "retention period has not elapsed"
                    )
                pipe.multi()
                pipe.delete(key)
                await pipe.execute()
                return True
            except WatchError as error:
                raise XAvatarError(
                    ErrorCode.VERSION_CONFLICT, "SessionRecord version conflict"
                ) from error
