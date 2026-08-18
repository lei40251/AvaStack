from __future__ import annotations

import asyncio
import os
from pathlib import Path

import grpc
from avastack.v1 import common_pb2, voice_conversion_pb2, voice_conversion_pb2_grpc
from avastack_common.config import load_config
from avastack_common.grpc_runtime import serve_grpc

from .core import (
    AudioFormat,
    ScriptedVoiceConversion,
    VoiceConversionAudioFrame,
    VoiceConversionStart,
)


# ---------------------------------------------------------------------------
# Voice Conversion 的 gRPC 服务：把双向流式 RPC 桥接到脚本化转换核心。
# ---------------------------------------------------------------------------
# 本模块是 voice_conversion_service 核心（纯逻辑）的 gRPC 传输适配层：
#   * 协议约定：请求流第一条必须是 start，之后是 audio（音频帧）或
#     control（CANCEL / END_OF_STREAM）消息；
#   * 桥接方式：把请求流规整为帧序列喂给 ScriptedVoiceConversion.convert，
#     再把转换器产出的 AudioChunk 翻译回 gRPC 响应消息；
#   * 连续流式转换：一次 Convert RPC 即一路语音流，转换在流内持续进行，
#     直到 CANCEL / END_OF_STREAM / 源耗尽才结束。
# ---------------------------------------------------------------------------
class VoiceConversionServicer(voice_conversion_pb2_grpc.VoiceConversionServiceServicer):
    """gRPC 服务实现：把双向流式 RPC Convert 桥接到脚本化转换核心。

    职责：
      * 校验协议约定（首条消息必须是 start，禁止重复 start）；
      * 把请求流中的 audio / control 消息翻译为帧序列喂给转换器；
      * 把转换器产出的 AudioChunk 翻译回 gRPC 响应消息；
      * 响应控制消息（CANCEL / END_OF_STREAM），并在源耗尽时补发 EOS。
    """
    def __init__(self, model: ScriptedVoiceConversion | None = None) -> None:
        """构造服务：可注入自定义转换器（便于测试），缺省用默认脚本转换器。"""
        self.model = model or ScriptedVoiceConversion()

    async def Convert(self, request_iterator, context):  # noqa: N802
        """双向流式转换：接收请求流，产出转换后的音频块流。

        ``request_iterator`` 为客户端请求的异步迭代器；``context`` 提供
        元数据与中止能力。协议要求第一条消息是 start（携带流参数），随后
        为 audio（音频帧）或 control（CANCEL / END_OF_STREAM）消息。
        """
        iterator = request_iterator.__aiter__()
        try:
            # 取出首条消息：请求流为空视为协议错误。
            first = await anext(iterator)
        except StopAsyncIteration:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "VC start message is required")
        # 首条消息必须是 start（携带流 ID / 配置 / 格式 / 代际），否则中止流。
        if first.WhichOneof("payload") != "start":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "VC start must be first")
        start = first.start

        # 内部帧生成器：把请求流规整为逐帧的 VoiceConversionAudioFrame 输入。
        # 与核心一致采用"一帧前瞻"：先暂存 audio 帧，收到下一帧或结束信号时
        # 再产出，从而能在流结束时正确地把末帧标记为 EOS。
        async def frames():
            pending = None
            async for request in iterator:
                kind = request.WhichOneof("payload")
                # 按 payload 类型分派：audio 帧、control 控制消息、重复 start 报错。
                if kind == "audio":
                    # 一帧前瞻：先产出上一帧，再暂存当前帧。
                    if pending is not None:
                        yield _frame(pending)
                    pending = request.audio
                elif kind == "control":
                    # 控制消息：CANCEL 取消底层流；END_OF_STREAM 标记流结束。
                    if request.control.type == voice_conversion_pb2.VoiceConversionControl.CANCEL:
                        # 取消：通知模型取消该语音流，随后结束输入生成器。
                        await self.model.cancel(start.voice_stream_id)
                        return
                    if (
                        request.control.type
                        == voice_conversion_pb2.VoiceConversionControl.END_OF_STREAM
                    ):
                        # 流结束：把暂存帧补上 EOS 标记后产出，结束输入。
                        if pending is not None:
                            yield _frame(pending, end_of_stream=True)
                        return
                elif kind == "start":
                    # 重复 start：协议违规，中止流。
                    await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "duplicate VC start")
            # 请求流自然结束：最后一个暂存帧补上 EOS 标记后产出。
            if pending is not None:
                yield _frame(pending, end_of_stream=True)

        # 把归一化后的帧流交给转换器，并把输出块翻译为 gRPC 响应消息。
        async for chunk in self.model.convert(
            frames(),
            start=VoiceConversionStart(
                voice_stream_id=start.voice_stream_id,
                voice_conversion_profile_id=start.voice_conversion_profile_id,
                input_format=_format(start.input_format),
                output_format=_format(start.output_format),
                generation=start.context.generation or 1,
            ),
        ):
            # 翻译输出块：透传上下文、流 ID、序号、时间戳、格式与 PCM，
            # 并保留 end_of_stream 标记。
            yield common_pb2.AudioChunk(
                context=start.context,
                stream_id=chunk.voice_stream_id,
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


def _format(fmt: common_pb2.AudioFormat) -> AudioFormat:
    """把协议层的 AudioFormat 消息翻译为 core 层的 AudioFormat 值对象。"""
    return AudioFormat(
        encoding=common_pb2.AudioFormat.Encoding.Name(fmt.encoding),
        sample_rate_hz=fmt.sample_rate_hz,
        channels=fmt.channels,
        frame_duration_ms=fmt.frame_duration_ms,
    )


def _frame(
    chunk: common_pb2.AudioChunk, *, end_of_stream: bool = False
) -> VoiceConversionAudioFrame:
    """把协议层的 AudioChunk 消息翻译为 core 层的 VoiceConversionAudioFrame。

    ``end_of_stream`` 参数与消息自带标记取或：任一为真即视为 EOS 帧。
    """
    fmt = chunk.format
    return VoiceConversionAudioFrame(
        pcm=chunk.pcm,
        sequence=chunk.sequence,
        media_timestamp_samples=chunk.media_timestamp_samples,
        sample_rate_hz=fmt.sample_rate_hz,
        channels=fmt.channels,
        frame_duration_ms=fmt.frame_duration_ms,
        encoding=common_pb2.AudioFormat.Encoding.Name(fmt.encoding),
        end_of_stream=end_of_stream or chunk.end_of_stream,
    )


async def main() -> None:
    """进程入口：加载配置、装配服务并启动 gRPC 服务（阻塞直到退出）。"""
    root = Path(__file__).parents[4]
    # 配置默认取仓库 dev-wsl-mock profile，可用 AVASTACK_CONFIG 环境变量覆盖。
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    servicer = VoiceConversionServicer()

    def register(server: grpc.aio.Server) -> None:
        # 把服务实现注册到 gRPC 服务器。
        voice_conversion_pb2_grpc.add_VoiceConversionServiceServicer_to_server(servicer, server)

    # 绑定地址：优先取环境变量 AVASTACK_BIND，否则用配置中的 VC 绑定地址。
    await serve_grpc(
        bind=os.environ.get("AVASTACK_BIND", config.scheduler.bindings.voice_conversion),
        service_name="avastack.v1.VoiceConversionService",
        register=register,
    )


if __name__ == "__main__":
    asyncio.run(main())
