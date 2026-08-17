from __future__ import annotations

import asyncio
import os
from pathlib import Path
from time import time

import grpc
from google.protobuf import empty_pb2
from xavatar.v1 import common_pb2, scheduler_pb2, scheduler_pb2_grpc
from xavatar_common.config import load_config
from xavatar_common.errors import XAvatarError
from xavatar_common.grpc_runtime import abort_xavatar, metadata_value, serve_grpc

from .core import Lease, ResourceRequirement, Scope, StaticScheduler

KIND_TO_SERVICE = {
    scheduler_pb2.RESOURCE_KIND_ORCHESTRATOR: "orchestrator",
    scheduler_pb2.RESOURCE_KIND_AVATAR: "avatar",
    scheduler_pb2.RESOURCE_KIND_ASR: "asr",
    scheduler_pb2.RESOURCE_KIND_LLM: "llm",
    scheduler_pb2.RESOURCE_KIND_TTS: "tts",
    scheduler_pb2.RESOURCE_KIND_VOICE_CONVERSION: "voice_conversion",
}
SERVICE_TO_KIND = {value: key for key, value in KIND_TO_SERVICE.items()}
SCOPE_FROM_PROTO = {
    common_pb2.LEASE_SCOPE_SESSION: Scope.SESSION,
    common_pb2.LEASE_SCOPE_STREAM: Scope.STREAM,
    common_pb2.LEASE_SCOPE_TASK: Scope.TASK,
}
SCOPE_TO_PROTO = {value: key for key, value in SCOPE_FROM_PROTO.items()}


def lease_proto(lease: Lease) -> common_pb2.Lease:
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
    def __init__(self, scheduler: StaticScheduler) -> None:
        self.scheduler = scheduler

    async def AcquireResources(self, request, context):  # noqa: N802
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
        except XAvatarError as error:
            await abort_xavatar(context, error)

    async def RenewLease(self, request, context):  # noqa: N802
        try:
            lease = await self.scheduler.renew(
                request.lease_id,
                owner_instance_id=request.owner_instance_id,
                owner_epoch=request.owner_epoch,
            )
            return lease_proto(lease)
        except XAvatarError as error:
            await abort_xavatar(context, error)

    async def ReleaseLease(self, request, context):  # noqa: N802
        await self.scheduler.release(request.lease_id)
        return empty_pb2.Empty()

    async def RegisterInstance(self, request, context):  # noqa: N802
        return request.registration

    async def Heartbeat(self, request, context):  # noqa: N802
        return scheduler_pb2.HeartbeatResponse(
            accepted=not self.scheduler.draining,
            expires_unix_ms=int(time() * 1000 + 30_000),
            draining=self.scheduler.draining,
        )

    async def BeginDrain(self, request, context):  # noqa: N802
        await self.scheduler.begin_drain()
        return empty_pb2.Empty()


async def main() -> None:
    root = Path(__file__).parents[4]
    profile_path = os.environ.get("XAVATAR_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    config = load_config(profile_path)
    scheduler = StaticScheduler(config.scheduler.bindings.model_dump())
    servicer = SchedulerServicer(scheduler)
    bind = os.environ.get("XAVATAR_BIND", config.services.scheduler)

    def register(server: grpc.aio.Server) -> None:
        scheduler_pb2_grpc.add_ResourceSchedulerServiceServicer_to_server(servicer, server)

    await serve_grpc(
        bind=bind,
        service_name="xavatar.v1.ResourceSchedulerService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())
