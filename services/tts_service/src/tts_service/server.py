"""TTS gRPC 服务端：把核心的确定性 TTS mock 暴露为 avastack.v1.TtsService。

本模块是"传输适配层"：负责把 gRPC 请求转换为 SynthesisRequest、把核心
产出的 AudioChunk 映射回 gRPC 音频流，并提供基于 synthesis_id 的取消 RPC。
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import grpc
from avastack.v1 import common_pb2, tts_pb2_grpc
from avastack_common.config import load_config
from avastack_common.grpc_runtime import serve_grpc
from google.protobuf import empty_pb2

from .core import AudioFormat, SynthesisRequest, ToneTTS, TtsScenario


class TtsServicer(tts_pb2_grpc.TtsServiceServicer):
    # 构造：默认持有共享的脚本化模型实例（也可注入自定义实例以便测试）。
    def __init__(self, model: ToneTTS | None = None) -> None:
        self.model = model or ToneTTS()

    # noqa: N802 —— gRPC 方法名与 proto 定义一致（大写开头），刻意保留。
    # 服务端流式合成 RPC：客户端发一个请求，服务端持续回推音频块流。
    async def Synthesize(self, request, context):  # noqa: N802
        # 把 gRPC 请求转换为核心的 SynthesisRequest。
        # 编码字段：protobuf 存的是枚举数值，这里映射回枚举名字符串
        # （如 "PCM_S16LE"），与核心 AudioFormat.encoding 的字符串语义对齐。
        fmt = request.target_audio_format
        core_request = SynthesisRequest(
            synthesis_id=request.synthesis_id,
            voice_id=request.voice_id,
            text=request.text,
            speaking_rate=request.speaking_rate or 1.0,
            target_audio_format=AudioFormat(
                encoding=common_pb2.AudioFormat.Encoding.Name(fmt.encoding),
                sample_rate_hz=fmt.sample_rate_hz,
                channels=fmt.channels,
                frame_duration_ms=fmt.frame_duration_ms,
            ),
            segment_index=request.segment_index,
            generation=request.context.generation or 1,
        )
        # 消费核心的音频块流，逐块映射为 gRPC 的 AudioChunk。
        async for chunk in self.model.synthesize(core_request):
            yield common_pb2.AudioChunk(
                context=request.context,
                stream_id=chunk.synthesis_id,
                sequence=chunk.sequence,
                media_timestamp_samples=chunk.media_timestamp_samples,
                format=common_pb2.AudioFormat(
                    encoding=common_pb2.AudioFormat.PCM_S16LE,
                    sample_rate_hz=chunk.format.sample_rate_hz,
                    channels=chunk.format.channels,
                    frame_duration_ms=chunk.format.frame_duration_ms,
                ),
                pcm=chunk.pcm,
                end_of_stream=chunk.end_of_stream,
            )

    # 取消 RPC：按 synthesis_id 取消进行中的合成，返回空响应。
    async def Cancel(self, request, context):  # noqa: N802
        await self.model.cancel(request.synthesis_id)
        return empty_pb2.Empty()


async def main() -> None:
    """加载配置并启动 gRPC 服务；入口函数，供 __main__ 调用。"""
    # 定位仓库根目录（本文件位于 services/tts_service/src/tts_service/ 下，
    # 向上 4 级即仓库根），默认读取 dev-wsl-mock 开发配置。
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    # The running M1 profile emits one second of deterministic audio so
    # interruption and queue flushing are observable end to end.
    # （译文）运行中的 M1 配置档会产出约 1 秒的确定性音频（50 块 × 20 ms），
    # 使得"打断 / 队列冲刷"行为在端到端测试中可观察、可复现。
    servicer = TtsServicer(ToneTTS(TtsScenario(chunk_count=50, chunk_interval_ms=20)))

    # 注册回调：把本 servicer 挂到 gRPC 服务器上。
    def register(server: grpc.aio.Server) -> None:
        tts_pb2_grpc.add_TtsServiceServicer_to_server(servicer, server)

    # 启动 gRPC 服务：绑定地址默认取自调度器配置的 tts 绑定项，
    # 也支持通过环境变量 AVASTACK_BIND 覆盖（便于本地联调）。
    await serve_grpc(
        bind=os.environ.get("AVASTACK_BIND", config.scheduler.bindings.tts),
        service_name="avastack.v1.TtsService",
        register=register,
    )


# 脚本直接运行时启动异步主流程。
if __name__ == "__main__":
    asyncio.run(main())
