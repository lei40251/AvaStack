"""gRPC 服务运行时的通用辅助（错误翻译、元数据读取、服务生命周期）。

职责：
- GRPC_STATUS：把 avastack_common 的错误码映射为 gRPC StatusCode，
  使各服务以统一的 gRPC 错误语义暴露失败（与 errors.HTTP_STATUS 对应）；
- abort_avastack / metadata_value：Servicer 上下文相关的便捷函数；
- serve_grpc：拉起一个 gRPC aio 服务端，注册业务服务与健康检查服务，
  并处理 SIGINT/SIGTERM 的优雅停机（先置 NOT_SERVING 再带宽限停机）。

跨进程通信契约定义在 api/proto/avastack/v1，本模块不涉及具体业务 RPC。
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable

import grpc
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from .errors import AvaStackError, ErrorCode

# 错误码 -> gRPC 状态码 映射。
# 注意与 errors.HTTP_STATUS 的差异：gRPC 侧把 VERSION_CONFLICT 译为 ABORTED、
# 模型/特性类错误译为 UNIMPLEMENTED，以贴合 gRPC 语义；INTERNAL/UNAVAILABLE
# 等系统级错误原样保留，便于客户端与网关统一重试策略。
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


async def abort_avastack(context: grpc.aio.ServicerContext, error: AvaStackError) -> None:
    """以标准 gRPC 错误终止当前 RPC。

    参数：
        context: gRPC aio Servicer 上下文；
        error: 需要上报的 AvaStackError。
    效果：以映射后的状态码与 "CODE:message" 格式的详情字符串 abort 本次调用，
    调用方无需再关心 gRPC 状态码的选择。
    """
    await context.abort(GRPC_STATUS[error.code], f"{error.code}:{error.message}")


def metadata_value(context: grpc.aio.ServicerContext, key: str) -> str | None:
    """从调用元数据（metadata）中读取指定键的值。

    参数：
        context: gRPC aio Servicer 上下文；
        key: 元数据键名（大小写敏感）。
    返回：
        找到时返回对应值字符串，否则返回 None。用于读取 request_id、
        tenant_id、幂等键等随调用传递的上下文信息。
    """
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
    """启动并运行一个 gRPC 服务（阻塞直至收到停机信号）。

    参数（全部为关键字参数）：
        bind: 监听地址，形如 "127.0.0.1:50051"；
        service_name: 本服务在健康检查中登记的名称（如 "avastack.orchestrator"）；
        register: 回调，用于向 server 注册业务 Servicer；
        grace_seconds: 优雅停机宽限秒数。
    说明：
        - 消息体大小限制为 4 MiB、最大并发 RPC 128，避免单服务独占资源；
        - 同时登记服务级与全局（""）健康检查为 SERVING；
        - 收到 SIGINT/SIGTERM 后先把健康状态置为 NOT_SERVING（摘流），
          再宽限停机，最后等待服务端真正退出。
    """
    server = grpc.aio.server(
        options=[
            # 4 MiB 收发上限：除媒体大载荷外的常规消息足够用，且可防滥用。
            ("grpc.max_receive_message_length", 4 * 1024 * 1024),
            ("grpc.max_send_message_length", 4 * 1024 * 1024),
        ],
        maximum_concurrent_rpcs=128,
    )
    register(server)
    health_servicer = health.aio.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
    server.add_insecure_port(bind)
    # 先登记为 SERVING 再 start()：保证服务启动瞬间健康检查即可用。
    await health_servicer.set(service_name, health_pb2.HealthCheckResponse.SERVING)
    # 空服务名是 gRPC 健康检查协议的“全局”键，代表整机健康。
    await health_servicer.set("", health_pb2.HealthCheckResponse.SERVING)
    await server.start()

    # 把 SIGINT/SIGTERM 转为 asyncio.Event；不支持信号处理的平台静默跳过。
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stopping.set)
        except NotImplementedError:
            pass

    # 同时等待“服务端自行终止”与“收到停机信号”，谁先完成处理谁。
    waiter = asyncio.create_task(server.wait_for_termination(), name=f"{service_name}-server")
    stop_waiter = asyncio.create_task(stopping.wait(), name=f"{service_name}-shutdown")
    done, _ = await asyncio.wait({waiter, stop_waiter}, return_when=asyncio.FIRST_COMPLETED)
    if stop_waiter in done:
        # 信号触发停机：先摘健康、再宽限停机、最后等服务端完全退出。
        await health_servicer.set(service_name, health_pb2.HealthCheckResponse.NOT_SERVING)
        await server.stop(grace_seconds)
        await waiter
    else:
        # 服务端自行终止（罕见）：取消停机等待任务即可。
        stop_waiter.cancel()
        await asyncio.gather(stop_waiter, return_exceptions=True)
