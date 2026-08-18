"""资源调度器 gRPC 服务端：把静态调度器核心暴露为 avastack.v1.ResourceSchedulerService。

本模块是"传输适配层"：负责把 protobuf 的 ResourceKind/LeaseScope 映射为核心层的
服务名/Scope，并实现资源获取、租约续租、租约释放、实例注册、心跳与排空共 6 个 RPC。
M1 阶段使用 StaticScheduler（从配置 scheduler.bindings 读取固定端点）。
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from time import time

import grpc
from avastack.v1 import common_pb2, scheduler_pb2, scheduler_pb2_grpc
from avastack_common.config import load_config
from avastack_common.errors import AvaStackError
from avastack_common.grpc_runtime import abort_avastack, metadata_value, serve_grpc
from google.protobuf import empty_pb2

from .core import Lease, ResourceRequirement, Scope, StaticScheduler

# protobuf 资源种类 <-> 核心层服务名 的双向映射。
KIND_TO_SERVICE = {
    scheduler_pb2.RESOURCE_KIND_ORCHESTRATOR: "orchestrator",
    scheduler_pb2.RESOURCE_KIND_AVATAR: "avatar",
    scheduler_pb2.RESOURCE_KIND_ASR: "asr",
    scheduler_pb2.RESOURCE_KIND_LLM: "llm",
    scheduler_pb2.RESOURCE_KIND_TTS: "tts",
    scheduler_pb2.RESOURCE_KIND_VOICE_CONVERSION: "voice_conversion",
}
SERVICE_TO_KIND = {value: key for key, value in KIND_TO_SERVICE.items()}

# protobuf 租约作用域 <-> 核心层 Scope 的双向映射。
SCOPE_FROM_PROTO = {
    common_pb2.LEASE_SCOPE_SESSION: Scope.SESSION,
    common_pb2.LEASE_SCOPE_STREAM: Scope.STREAM,
    common_pb2.LEASE_SCOPE_TASK: Scope.TASK,
}
SCOPE_TO_PROTO = {value: key for key, value in SCOPE_FROM_PROTO.items()}


def lease_proto(lease: Lease) -> common_pb2.Lease:
    """把核心层租约对象转换为 protobuf 的 Lease（用于续租响应）。

    注意：此处 expires_unix_ms 使用固定的 60s 偏移（与 StaticScheduler 的
    lease_ttl_seconds 一致），仅用于对外表达"仍有效"的过期时间。
    """
    return common_pb2.Lease(
        lease_id=lease.lease_id,
        expires_unix_ms=int((time() + 60.0) * 1000),
        scope=SCOPE_TO_PROTO[lease.scope],
        scope_id=lease.scope_id,
        owner_instance_id=lease.owner_instance_id,
        owner_epoch=lease.owner_epoch,
        state=common_pb2.LEASE_STATE_ACTIVE,
    )


class SchedulerServicer(scheduler_pb2_grpc.ResourceSchedulerServiceServicer):
    """把 StaticScheduler 暴露为 gRPC 服务的 servicer。"""

    def __init__(self, scheduler: StaticScheduler) -> None:
        """持有共享的静态调度器实例（配置绑定来自 dev-wsl-* 配置档）。"""
        self.scheduler = scheduler

    async def AcquireResources(self, request, context):  # noqa: N802
        """资源获取 RPC：把请求映射为核心层 acquire 调用并返回绑定结果。

        - 把 protobuf ResourceKind 映射为服务名，ResourceRequirement 携带 model_group；
        - owner_instance_id 从 gRPC 元数据 x-service-instance-id 读取（STREAM/TASK
          租约要求真实调用方身份，见 core.acquire 的校验）。
        """
        try:
            scope = SCOPE_FROM_PROTO[request.scope]
            requirements = tuple(
                ResourceRequirement(KIND_TO_SERVICE[item.kind], item.model_group or "test")
                for item in request.requirements
            )
            lease = await self.scheduler.acquire(
                tenant_id=request.tenant_id or request.context.tenant_id,
                scope=scope,
                scope_id=request.scope_id,
                requirements=requirements,
                owner_instance_id=metadata_value(context, "x-service-instance-id"),
            )
            return scheduler_pb2.ResourceBindings(
                lease_id=lease.lease_id,
                expires_unix_ms=int(time() * 1000 + 60_000),
                scope=SCOPE_TO_PROTO[lease.scope],
                scope_id=lease.scope_id,
                owner_instance_id=lease.owner_instance_id,
                owner_epoch=lease.owner_epoch,
                resources=[
                    scheduler_pb2.BoundResource(
                        kind=SERVICE_TO_KIND[service],
                        endpoint=common_pb2.InstanceEndpoint(
                            instance_id=f"static-{endpoint.replace(':', '-')}",
                            endpoint=endpoint,
                            model_id="test",
                        ),
                    )
                    for service, endpoint in lease.bindings.items()
                ],
            )
        except (KeyError, ValueError) as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def RenewLease(self, request, context):  # noqa: N802
        """续租 RPC：校验 owner 身份后延长租约过期时间。"""
        try:
            lease = await self.scheduler.renew(
                request.lease_id,
                owner_instance_id=request.owner_instance_id,
                owner_epoch=request.owner_epoch,
            )
            return lease_proto(lease)
        except AvaStackError as error:
            await abort_avastack(context, error)

    async def ReleaseLease(self, request, context):  # noqa: N802
        """释放租约 RPC：按 lease_id 释放，幂等（不存在时静默返回）。"""
        await self.scheduler.release(request.lease_id)
        return empty_pb2.Empty()

    async def RegisterInstance(self, request, context):  # noqa: N802
        """实例注册 RPC：M1 静态调度器无需注册表，原样回传注册信息。"""
        return request.registration

    async def Heartbeat(self, request, context):  # noqa: N802
        """心跳 RPC：报告是否接受新租约（排空期间拒绝）与下次心跳时间。"""
        return scheduler_pb2.HeartbeatResponse(
            accepted=not self.scheduler.draining,
            expires_unix_ms=int(time() * 1000 + 30_000),
            draining=self.scheduler.draining,
        )

    async def BeginDrain(self, request, context):  # noqa: N802
        """开始排空 RPC：置位 draining 标志，之后新 acquire 会被拒绝。"""
        await self.scheduler.begin_drain()
        return empty_pb2.Empty()


async def main() -> None:
    """加载配置并启动 gRPC 服务；进程入口。"""
    root = Path(__file__).parents[4]
    profile_path = os.environ.get(
        "AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml")
    )
    config = load_config(profile_path)
    scheduler = StaticScheduler(config.scheduler.bindings.model_dump())
    servicer = SchedulerServicer(scheduler)
    bind = os.environ.get("AVASTACK_BIND", config.services.scheduler)

    def register(server: grpc.aio.Server) -> None:
        scheduler_pb2_grpc.add_ResourceSchedulerServiceServicer_to_server(servicer, server)

    await serve_grpc(
        bind=bind,
        service_name="avastack.v1.ResourceSchedulerService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())