"""模型服务 gRPC 契约的进程内集成测试（TEST-CT-004/005/006/021）。

在内存中启动 ASR/LLM/TTS/Voice Conversion 四个 Mock 服务的 gRPC 服务端，
用生成的 stub 走正式双向/单向流，验证流式契约：ASR 语音边界与唯一
final（FR-004）、LLM 确定性 delta 流（FR-005）、TTS 24 kHz PCM 流
（FR-006）、Voice Conversion 24 kHz 输出（FR-033）。
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import grpc
import pytest
from asr_service.server import AsrServicer
from avastack.v1 import (
    asr_pb2,
    asr_pb2_grpc,
    common_pb2,
    llm_pb2,
    llm_pb2_grpc,
    tts_pb2,
    tts_pb2_grpc,
    voice_conversion_pb2,
    voice_conversion_pb2_grpc,
)
from llm_service.server import LlmServicer
from tts_service.server import TtsServicer
from voice_conversion_service.server import VoiceConversionServicer


def context() -> common_pb2.RequestContext:
    """构造带全字段的公共请求上下文（request_id/trace_id/tenant_id 等）。"""
    return common_pb2.RequestContext(
        request_id="req-1",
        trace_id="trace-1",
        tenant_id="tenant-1",
        session_id="session-1",
        generation=1,
    )


def audio_format(sample_rate_hz: int) -> common_pb2.AudioFormat:
    """构造 PCM_S16LE、单声道、20 ms 帧的 AudioFormat，采样率可指定。"""
    return common_pb2.AudioFormat(
        encoding=common_pb2.AudioFormat.PCM_S16LE,
        sample_rate_hz=sample_rate_hz,
        channels=1,
        frame_duration_ms=20,
    )


async def start_server(register: Callable[[grpc.aio.Server], None]):
    """在随机空闲端口启动内存 gRPC 服务，返回 (server, channel)。"""
    server = grpc.aio.server()
    register(server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    return server, channel


@pytest.mark.asyncio
async def test_asr_grpc_stream_emits_final_and_boundaries() -> None:
    """ASR gRPC 双向流：语音边界与唯一 final（TEST-CT-004，FR-004）。

    上行 start（16 kHz 格式）-> 一帧 640 字节 PCM -> END_OF_STREAM；
    断言首事件为 SPEECH_START、存在 is_final 且文本为“你好”的
    transcript、末事件为 SPEECH_END。
    """
    server, channel = await start_server(
        lambda value: asr_pb2_grpc.add_AsrServiceServicer_to_server(AsrServicer(), value)
    )

    async def requests() -> AsyncIterator[asr_pb2.AsrStreamRequest]:
        yield asr_pb2.AsrStreamRequest(
            start=asr_pb2.AsrStart(
                context=context(),
                stream_id="asr-1",
                language="zh-CN",
                audio_format=audio_format(16_000),
            )
        )
        yield asr_pb2.AsrStreamRequest(
            audio=common_pb2.AudioChunk(
                context=context(),
                stream_id="asr-1",
                sequence=1,
                format=audio_format(16_000),
                pcm=b"\0" * 640,
            )
        )
        yield asr_pb2.AsrStreamRequest(
            control=asr_pb2.AsrControl(type=asr_pb2.AsrControl.END_OF_STREAM)
        )

    try:
        events = [
            event async for event in asr_pb2_grpc.AsrServiceStub(channel).Recognize(requests())
        ]
        assert events[0].speech_boundary.type == asr_pb2.SpeechBoundary.SPEECH_START
        assert any(
            event.transcript.is_final and event.transcript.text == "你好" for event in events
        )
        assert events[-1].speech_boundary.type == asr_pb2.SpeechBoundary.SPEECH_END
    finally:
        await channel.close()
        await server.stop(None)


@pytest.mark.asyncio
async def test_llm_grpc_stream_is_deterministic() -> None:
    """LLM gRPC 流确定性输出（TEST-CT-005，FR-005）。

    以 temperature=0.0 请求生成，断言拼接的 delta 文本等于确定性
    回复“你好，很高兴见到你。”，且末事件 finish.reason 为 stop。
    """
    server, channel = await start_server(
        lambda value: llm_pb2_grpc.add_LlmServiceServicer_to_server(LlmServicer(), value)
    )
    try:
        request = llm_pb2.GenerateRequest(
            context=context(),
            generation_id="gen-1",
            model_group="test",
            messages=[llm_pb2.ChatMessage(role="user", content="你好")],
            temperature=0.0,
        )
        events = [event async for event in llm_pb2_grpc.LlmServiceStub(channel).Generate(request)]
        assert "".join(event.text_delta for event in events) == "你好，很高兴见到你。"
        assert events[-1].finish.reason == "stop"
    finally:
        await channel.close()
        await server.stop(None)


@pytest.mark.asyncio
async def test_tts_grpc_stream_outputs_24khz_pcm() -> None:
    """TTS gRPC 流：24 kHz PCM 分块输出（TEST-CT-006，FR-006）。

    断言恰好输出 3 个 chunk，全部为 24 kHz、每块 960 字节 PCM，
    且末块 end_of_stream=True（EOS 唯一）。
    """
    server, channel = await start_server(
        lambda value: tts_pb2_grpc.add_TtsServiceServicer_to_server(TtsServicer(), value)
    )
    try:
        request = tts_pb2.SynthesizeRequest(
            context=context(),
            synthesis_id="tts-1",
            voice_id="test-voice",
            text="你好",
            speaking_rate=1.0,
            target_audio_format=audio_format(24_000),
        )
        chunks = [chunk async for chunk in tts_pb2_grpc.TtsServiceStub(channel).Synthesize(request)]
        assert len(chunks) == 3
        assert all(chunk.format.sample_rate_hz == 24_000 for chunk in chunks)
        assert all(len(chunk.pcm) == 960 for chunk in chunks)
        assert chunks[-1].end_of_stream
    finally:
        await channel.close()
        await server.stop(None)


@pytest.mark.asyncio
async def test_voice_conversion_grpc_stream_outputs_24khz_pcm() -> None:
    """Voice Conversion gRPC 双向流：24 kHz PCM 输出（TEST-CT-021，FR-033）。

    上行 start（16 kHz 输入、24 kHz 输出）-> 一帧 640 字节 PCM ->
    END_OF_STREAM；断言输出恰好 1 个 chunk，24 kHz、960 字节、带 EOS。
    """
    server, channel = await start_server(
        lambda value: voice_conversion_pb2_grpc.add_VoiceConversionServiceServicer_to_server(
            VoiceConversionServicer(), value
        )
    )

    async def requests() -> AsyncIterator[voice_conversion_pb2.VoiceConversionRequest]:
        yield voice_conversion_pb2.VoiceConversionRequest(
            start=voice_conversion_pb2.VoiceConversionStart(
                context=context(),
                voice_stream_id="vc-1",
                voice_conversion_profile_id="test",
                input_format=audio_format(16_000),
                output_format=audio_format(24_000),
            )
        )
        yield voice_conversion_pb2.VoiceConversionRequest(
            audio=common_pb2.AudioChunk(
                context=context(),
                stream_id="vc-1",
                sequence=1,
                format=audio_format(16_000),
                pcm=b"\0" * 640,
            )
        )
        yield voice_conversion_pb2.VoiceConversionRequest(
            control=voice_conversion_pb2.VoiceConversionControl(
                type=voice_conversion_pb2.VoiceConversionControl.END_OF_STREAM
            )
        )

    try:
        chunks = [
            chunk
            async for chunk in voice_conversion_pb2_grpc.VoiceConversionServiceStub(
                channel
            ).Convert(requests())
        ]
        assert len(chunks) == 1
        assert chunks[0].format.sample_rate_hz == 24_000
        assert len(chunks[0].pcm) == 960
        assert chunks[0].end_of_stream
    finally:
        await channel.close()
        await server.stop(None)
