from __future__ import annotations

import asyncio
import os
from pathlib import Path

import grpc
from google.protobuf import empty_pb2
from xavatar.v1 import llm_pb2, llm_pb2_grpc
from xavatar_common.config import load_config
from xavatar_common.grpc_runtime import serve_grpc

from .core import GenerateRequest, LlmEventType, ScriptedLLM


class LlmServicer(llm_pb2_grpc.LlmServiceServicer):
    def __init__(self, model: ScriptedLLM | None = None) -> None:
        self.model = model or ScriptedLLM()

    async def Generate(self, request, context):  # noqa: N802
        generation = request.context.generation or 1
        core_request = GenerateRequest(
            generation_id=request.generation_id,
            messages=tuple((message.role, message.content) for message in request.messages),
            model_group=request.model_group or "test",
            max_tokens=request.max_tokens,
            temperature=request.temperature,
            generation=generation,
        )
        async for event in self.model.generate(core_request):
            response = llm_pb2.GenerateEvent(context=request.context, sequence=event.sequence)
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

    async def Cancel(self, request, context):  # noqa: N802
        await self.model.cancel(request.generation_id)
        return empty_pb2.Empty()


async def main() -> None:
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("XAVATAR_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    servicer = LlmServicer()

    def register(server: grpc.aio.Server) -> None:
        llm_pb2_grpc.add_LlmServiceServicer_to_server(servicer, server)

    await serve_grpc(
        bind=os.environ.get("XAVATAR_BIND", config.scheduler.bindings.llm),
        service_name="xavatar.v1.LlmService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())
