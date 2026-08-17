from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from .errors import ErrorCode, XAvatarError

GRPC_STATUS = {
    ErrorCode.INVALID_REQUEST: grpc.StatusCode.INVALID_ARGUMENT,
    ErrorCode.INVALID_ARGUMENT: grpc.StatusCode.INVALID_ARGUMENT,
    ErrorCode.UNAUTHENTICATED: grpc.StatusCode.UNAUTHENTICATED,
    ErrorCode.PERMISSION_DENIED: grpc.StatusCode.PERMISSION_DENIED,
    ErrorCode.NOT_FOUND: grpc.StatusCode.NOT_FOUND,
    ErrorCode.ALREADY_EXISTS: grpc.StatusCode.ALREADY_EXISTS,
    ErrorCode.FAILED_PRECONDITION: grpc.StatusCode.FAILED_PRECONDITION,
    ErrorCode.VERSION_CONFLICT: grpc.StatusCode.ABORTED,
    ErrorCode.RESOURCE_EXHAUSTED: grpc.StatusCode.RESOURCE_EXHAUSTED,
    ErrorCode.MODEL_NOT_SUPPORTED: grpc.StatusCode.UNIMPLEMENTED,
    ErrorCode.UNSUPPORTED_ACTION: grpc.StatusCode.UNIMPLEMENTED,
    ErrorCode.FEATURE_DISABLED: grpc.StatusCode.UNIMPLEMENTED,
    ErrorCode.DEADLINE_EXCEEDED: grpc.StatusCode.DEADLINE_EXCEEDED,
    ErrorCode.CANCELLED: grpc.StatusCode.CANCELLED,
    ErrorCode.UNAVAILABLE: grpc.StatusCode.UNAVAILABLE,
    ErrorCode.INTERNAL: grpc.StatusCode.INTERNAL,
}


async def abort_xavatar(context: grpc.aio.ServicerContext, error: XAvatarError) -> None:
    await context.abort(GRPC_STATUS[error.code], f"{error.code}:{error.message}")


def metadata_value(context: grpc.aio.ServicerContext, key: str) -> str | None:
    for item in context.invocation_metadata():
        if item.key == key:
            return item.value
    return None


async def serve_grpc(
    *,
    bind: str,
    service_name: str,
    register: Callable[[grpc.aio.Server], None],
    grace_seconds: float = 5.0,
) -> None:
    server = grpc.aio.server(
        options=[
            ("grpc.max_receive_message_length", 4 * 1024 * 1024),
            ("grpc.max_send_message_length", 4 * 1024 * 1024),
        ],
        maximum_concurrent_rpcs=128,
    )
    register(server)
    health_servicer = health.aio.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
    server.add_insecure_port(bind)
    await health_servicer.set(service_name, health_pb2.HealthCheckResponse.SERVING)
    await health_servicer.set("", health_pb2.HealthCheckResponse.SERVING)
    await server.start()

    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stopping.set)
        except NotImplementedError:
            pass

    waiter = asyncio.create_task(server.wait_for_termination(), name=f"{service_name}-server")
    stop_waiter = asyncio.create_task(stopping.wait(), name=f"{service_name}-shutdown")
    done, _ = await asyncio.wait({waiter, stop_waiter}, return_when=asyncio.FIRST_COMPLETED)
    if stop_waiter in done:
        await health_servicer.set(service_name, health_pb2.HealthCheckResponse.NOT_SERVING)
        await server.stop(grace_seconds)
        await waiter
    else:
        stop_waiter.cancel()
        await asyncio.gather(stop_waiter, return_exceptions=True)
