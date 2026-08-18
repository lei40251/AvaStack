"""会话目录 gRPC 服务端：把 SessionRecord 存储抽象暴露为 SessionDirectoryService。

本模块是"传输适配层"：负责 protobuf SessionRecord 与核心层 SessionRecord 的互转，
以及会话状态枚举的映射；提供创建、查询、乐观并发 CAS、清除 4 个 RPC。
M1 运行在 Redis 后端（RedisDirectory），会话记录为公开状态，不含媒体/提示词/凭证。
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from time import time

import grpc
import redis.asyncio as redis
from avastack.v1 import common_pb2, session_directory_pb2, session_directory_pb2_grpc
from avastack_common.config import load_config
from avastack_common.errors import AvaStackError
from avastack_common.grpc_runtime import abort_avastack, metadata_value, serve_grpc
from avastack_common.proto import pipeline_from_proto, pipeline_to_proto
from google.protobuf import empty_pb2

from .store import MemoryDirectory, RedisDirectory, SessionRecord, SessionStatus

# protobuf 会话状态 <-> 核心层 SessionStatus 的映射。
# 注意：核心层将 ALLOCATING/ALLOCATED/CONNECTING 三种早期状态统一折叠为 CREATING。
STATUS_FROM_PROTO = {
    common_pb2.SESSION_STATUS_ALLOCATING: SessionStatus.CREATING,
    common_pb2.SESSION_STATUS_ALLOCATED: SessionStatus.CREATING,
    common_pb2.SESSION_STATUS_CONNECTING: SessionStatus.CREATING,
    common_pb2.SESSION_STATUS_ACTIVE: SessionStatus.ACTIVE,
    common_pb2.SESSION_STATUS_RECONNECTING: SessionStatus.RECONNECTING,
    common_pb2.SESSION_STATUS_TERMINATING: SessionStatus.TERMINATING,
    common_pb2.SESSION_STATUS_TERMINATED: SessionStatus.TERMINATED,
    common_pb2.SESSION_STATUS_FAILED: SessionStatus.FAILED,
}
STATUS_TO_PROTO = {
    SessionStatus.CREATING: common_pb2.SESSION_STATUS_ALLOCATING,
    SessionStatus.ACTIVE: common_pb2.SESSION_STATUS_ACTIVE,
    SessionStatus.RECONNECTING: common_pb2.SESSION_STATUS_RECONNECTING,
    SessionStatus.TERMINATING: common_pb2.SESSION_STATUS_TERMINATING,
    SessionStatus.TERMINATED: common_pb2.SESSION_STATUS_TERMINATED,
    SessionStatus.FAILED: common_pb2.SESSION_STATUS_FAILED,
}


def endpoint(value: common_pb2.InstanceEndpoint) -> str:
    """从 protobuf 端点取回地址字符串（核心层只关心 endpoint 字段）。"""
    return value.endpoint


def endpoint_proto(value: str) -> common_pb2.InstanceEndpoint:
    """把地址字符串包装为 protobuf 端点（M1 用 static- 前缀的实例 ID）。"""
    return common_pb2.InstanceEndpoint(
        instance_id=f"static-{value.replace(':', '-')}", endpoint=value, model_id="test"
    )


def from_proto(value: session_directory_pb2.SessionRecord) -> SessionRecord:
    """把 protobuf 会话记录转换为核心层 SessionRecord（补默认时间戳）。"""
    now_ms = int(time() * 1000)
    return SessionRecord(
        session_id=value.session_id,
        tenant_id=value.tenant_id,
        pipeline=pipeline_from_proto(value.pipeline_spec),
        status=STATUS_FROM_PROTO[value.status],
        generation=value.generation,
        version=value.version,
        orchestrator_endpoint=endpoint(value.orchestrator_endpoint),
        avatar_endpoint=endpoint(value.avatar_endpoint),
        lease_id=value.session_lease_id,
        avatar_session_id=value.avatar_session_id or None,
        purge_after_unix_ms=value.purge_after_unix_ms or None,
        character_id=value.character_id,
        created_at_unix_ms=value.created_at_unix_ms or now_ms,
        updated_at_unix_ms=value.updated_at_unix_ms or now_ms,
        expires_at_unix_ms=value.expires_at_unix_ms,
    )


def to_proto(value: SessionRecord) -> session_directory_pb2.SessionRecord:
    """把核心层 SessionRecord 转换为 protobuf 会话记录。"""
    return session_directory_pb2.SessionRecord(
        session_id=value.session_id,
        tenant_id=value.tenant_id,
        pipeline_spec=pipeline_to_proto(value.pipeline),
        status=STATUS_TO_PROTO[value.status],
        version=value.version,
        generation=value.generation,
        session_lease_id=value.lease_id,
        orchestrator_endpoint=endpoint_proto(value.orchestrator_endpoint),
        avatar_endpoint=endpoint_proto(value.avatar_endpoint),
        avatar_session_id=value.avatar_session_id or "",
        created_at_unix_ms=value.created_at_unix_ms,
        updated_at_unix_ms=value.updated_at_unix_ms,
        expires_at_unix_ms=value.expires_at_unix_ms,
        purge_after_unix_ms=value.purge_after_unix_ms or 0,
        character_id=value.character_id,
    )


class DirectoryServicer(session_directory_pb2_grpc.SessionDirectoryServiceServicer):
    """把目录存储（内存或 Redis）暴露为 gRPC 服务的 servicer。"""

    def __init__(self, directory: MemoryDirectory | RedisDirectory) -> None:
        """持有共享的目录存储实例。"""
        self.directory = directory

    async def CreateSession(self, request, context):  # noqa: N802
        """创建会话 RPC：幂等——同 tenant + 同 Pipeline 的重复创建返回既有记录。"""
        try:
            return to_proto(await self.directory.create(from_proto(request)))
        except (KeyError, ValueError) as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def GetSession(self, request, context):  # noqa: N802
        """查询会话 RPC：按 session_id 与租户查询，不存在抛 NOT_FOUND。"""
        try:
            return to_proto(
                await self.directory.get(
                    request.session_id,
                    tenant_id=request.context.tenant_id or None,
                )
            )
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def CompareAndSetSession(self, request, context):  # noqa: N802
        """乐观并发 CAS RPC：仅在版本匹配时更新可变字段。

        先校验不可变字段（tenant/pipeline/两个端点/lease_id）未被改动，否则拒绝，
        保证 Session 的不可变 PipelineSpec 与稳定绑定不被 CAS 破坏（FR-032）。
        """
        try:
            desired = from_proto(request.desired)
            current = await self.directory.get(request.session_id)
            immutable = (
                desired.tenant_id,
                desired.pipeline,
                desired.orchestrator_endpoint,
                desired.avatar_endpoint,
                desired.lease_id,
            )
            expected = (
                current.tenant_id,
                current.pipeline,
                current.orchestrator_endpoint,
                current.avatar_endpoint,
                current.lease_id,
            )
            if immutable != expected:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "CompareAndSetSession attempted to change immutable fields",
                )
            updated = await self.directory.compare_and_set(
                request.session_id,
                expected_version=request.expected_version,
                status=desired.status,
                generation=desired.generation,
                avatar_session_id=desired.avatar_session_id,
                purge_after_unix_ms=desired.purge_after_unix_ms,
            )
            return to_proto(updated)
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def PurgeSession(self, request, context):  # noqa: N802
        """清除会话 RPC：仅授权给 Reaper（凭元数据 x-service-identity=reaper）。

        只有在会话已终止且保留期过后才允许物理删除（见 store.purge 的前置校验）。
        """
        try:
            await self.directory.purge(
                request.session_id,
                expected_version=request.expected_version,
                now_unix_ms=int(time() * 1000),
                authorized_reaper=metadata_value(context, "x-service-identity") == "reaper",
            )
            return empty_pb2.Empty()
        except AvaStackError as error:
            await abort_avastack(context, error)


async def main() -> None:
    """加载配置、连接 Redis 并启动 gRPC 服务；进程入口。"""
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    client = redis.from_url(config.storage.realtime_url, decode_responses=True)
    await client.ping()
    directory = RedisDirectory(client)
    servicer = DirectoryServicer(directory)
    bind = os.environ.get("AVASTACK_BIND", "127.0.0.1:50053")

    def register(server: grpc.aio.Server) -> None:
        session_directory_pb2_grpc.add_SessionDirectoryServiceServicer_to_server(servicer, server)

    try:
        await serve_grpc(
            bind=bind,
            service_name="avastack.v1.SessionDirectoryService",
            register=register,
        )
    finally:
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())