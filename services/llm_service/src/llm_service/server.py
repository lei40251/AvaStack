"""LLM gRPC 服务端：把核心的确定性 LLM mock 暴露为 avastack.v1.LlmService。

本模块是"传输适配层"：负责把 gRPC 请求转换为 GenerateRequest、把核心
产出的 LlmEvent 映射回 gRPC 响应流，并提供基于 generation_id 的取消 RPC。
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import grpc
from avastack.v1 import llm_pb2, llm_pb2_grpc
from avastack_common.config import load_config
from avastack_common.grpc_runtime import serve_grpc
from google.protobuf import empty_pb2

from .core import GenerateRequest, LlmEventType, ScriptedLLM


class LlmServicer(llm_pb2_grpc.LlmServiceServicer):
    # 构造：默认持有共享的脚本化模型实例（也可注入自定义实例以便测试）。
    def __init__(self, model: ScriptedLLM | None = None) -> None:
        self.model = model or ScriptedLLM()

    # noqa: N802 —— gRPC 方法名与 proto 定义一致（大写开头），刻意保留。
    # 服务端流式生成 RPC：客户端发一个请求，服务端持续回推事件流。
    async def Generate(self, request, context):  # noqa: N802
        # 生成轮次：请求上下文未显式给出时默认为 1。
        generation = request.context.generation or 1
        # 把 gRPC 请求转换为核心的 GenerateRequest；消息列表拍平成
        # (role, content) 二元组序列（核心本轮不解析内容）。
        core_request = GenerateRequest(
            generation_id=request.generation_id,
            messages=tuple((message.role, message.content) for message in request.messages),
            model_group=request.model_group or "test",
            max_tokens=request.max_tokens,
            temperature=request.temperature,
            generation=generation,
        )
        # 消费核心的异步事件流，逐条映射为 gRPC 响应。
        async for event in self.model.generate(core_request):
            response = llm_pb2.GenerateEvent(context=request.context, sequence=event.sequence)
            # 按事件类型填充不同的 oneof 负载：文本增量 / 用量统计 / 结束原因。
            if event.event_type is LlmEventType.DELTA:
                response.text_delta = event.text_delta
            elif event.event_type is LlmEventType.USAGE and event.usage is not None:
                response.usage.CopyFrom(
                    llm_pb2.Usage(
                        prompt_tokens=event.usage.prompt_tokens,
                        completion_tokens=event.usage.completion_tokens,
                        total_tokens=event.usage.total_tokens,
                    )
                )
            elif event.finish is not None:
                response.finish.CopyFrom(llm_pb2.Finish(reason=event.finish.reason))
            yield response

    # 取消 RPC：按 generation_id 取消进行中的生成，返回空响应。
    async def Cancel(self, request, context):  # noqa: N802
        await self.model.cancel(request.generation_id)
        return empty_pb2.Empty()


async def main() -> None:
    """加载配置并启动 gRPC 服务；入口函数，供 __main__ 调用。"""
    # 定位仓库根目录（本文件位于 services/llm_service/src/llm_service/ 下，
    # 向上 4 级即仓库根），默认读取 dev-wsl-mock 开发配置。
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    servicer = LlmServicer()

    # 注册回调：把本 servicer 挂到 gRPC 服务器上。
    def register(server: grpc.aio.Server) -> None:
        llm_pb2_grpc.add_LlmServiceServicer_to_server(servicer, server)

    # 启动 gRPC 服务：绑定地址默认取自调度器配置的 llm 绑定项，
    # 也支持通过环境变量 AVASTACK_BIND 覆盖（便于本地联调）。
    await serve_grpc(
        bind=os.environ.get("AVASTACK_BIND", config.scheduler.bindings.llm),
        service_name="avastack.v1.LlmService",
        register=register,
    )


# 脚本直接运行时启动异步主流程。
if __name__ == "__main__":
    asyncio.run(main())
