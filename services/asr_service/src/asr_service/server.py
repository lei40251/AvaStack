"""ASR gRPC 服务端：把核心的确定性 ASR mock 暴露为 avastack.v1.AsrService。

本模块是"传输适配层"：负责
  - 把 gRPC 请求流（AsrStreamRequest）解析为内部音频帧语义；
  - 在服务端实现一个轻量 mock VAD（基于 PCM 峰值判断是否有人声）；
  - 把核心产出的 AsrEvent 映射回 gRPC 响应流（AsrStreamEvent）。
模型权重、协议转换与业务校验都在这一层完成，核心 core.py 保持纯净。
"""

from __future__ import annotations

import asyncio
import os
import struct
from pathlib import Path

import grpc
from avastack.v1 import asr_pb2, asr_pb2_grpc, common_pb2
from avastack_common.config import load_config
from avastack_common.grpc_runtime import serve_grpc

from .core import ASR_BYTES_PER_FRAME, ASR_SAMPLES_PER_FRAME, ScriptedASR

# mock VAD 参数：连续多少帧静音（低于峰值阈值）后判定一次语音结束。
SILENCE_FRAMES_TO_FINAL = 5
# 语音判定阈值：一帧 PCM 采样绝对值的峰值达到该值即视为"有人声"。
# 256 = 满幅 32768 的约 0.8%，纯静音帧通常远低于此值。
SPEECH_PEAK_THRESHOLD = 256


class AsrServicer(asr_pb2_grpc.AsrServiceServicer):
    """Long-lived deterministic ASR stream with mock VAD and repeatable utterances."""

    # 服务端默认持有共享的脚本化模型实例（也可注入自定义实例以便测试）。
    def __init__(self, model: ScriptedASR | None = None) -> None:
        self.model = model or ScriptedASR()

    # noqa: N802 —— gRPC 要求方法名与 proto 定义一致（大写开头），
    # 因此这里的 Recognize 命名是刻意的，屏蔽 ruff 的命名告警。
    # 双向流式识别 RPC：请求流必须以 start 消息起始，随后按需发送
    # control / audio 消息；响应流持续回推事件，直到流结束或取消。
    async def Recognize(self, request_iterator, context):  # noqa: N802
        # 双向流：这里先取出第一个请求（必须是 start 消息）。
        iterator = request_iterator.__aiter__()
        try:
            first = await anext(iterator)
        except StopAsyncIteration:
            # 空请求流：拒绝，要求客户端必须发送 start 消息。
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "ASR start message is required")
        # 首条消息必须是 start（而不是 control/audio），否则拒绝。
        if first.WhichOneof("message") != "start":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "ASR start must be first")
        start = first.start
        # 校验请求的音频格式：必须是 16 kHz 单声道 PCM_S16LE 20 ms。
        try:
            _validate_format(start.audio_format)
        except ValueError as error:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))

        # ---- 一次识别的会话状态（均为闭包内局部变量）----
        # utterance_index：已开始（含本次）的语音段计数。
        utterance_index = 0
        # utterance_id：当前语音段标识（stream_id:utterance-N）。
        utterance_id = ""
        # revision：当前语音段的事件版本号（单调递增）。
        revision = 0
        # partial_index：剧本中已吐出的中间结果下标。
        partial_index = 0
        # speech_active：mock VAD 当前是否处于语音段内。
        speech_active = False
        # silence_frames：连续静音帧计数（达到阈值即结束语音段）。
        silence_frames = 0
        # saw_audio：是否收到过任意音频帧。
        saw_audio = False
        # expected_sequence：期望的下一个音频帧序号（严格连续）。
        expected_sequence = 1
        # expected_timestamp：期望的媒体时间戳（每帧 +320 采样点）。
        expected_timestamp = 0

        # 开始一个语音段：递增计数、生成 utterance_id、重置 revision 与
        # partial_index，并立即产出 SPEECH_START 边界事件。
        async def begin_utterance():
            nonlocal utterance_index, utterance_id, revision, partial_index, speech_active
            utterance_index += 1
            utterance_id = f"{start.stream_id}:utterance-{utterance_index}"
            revision = 1
            partial_index = 0
            speech_active = True
            return _boundary(
                start.context,
                utterance_id,
                revision,
                asr_pb2.SpeechBoundary.SPEECH_START,
                0,
            )

        # 结束一个语音段：补发剩余的中间结果、产出 FINAL 与 SPEECH_END，
        # 并复位 VAD 状态，返回本段收尾产生的事件列表。
        async def finish_utterance():
            nonlocal revision, partial_index, speech_active, silence_frames
            events: list[asr_pb2.AsrStreamEvent] = []
            # 补发剧本中尚未吐出的中间结果（is_final=False）。
            while partial_index < len(self.model.scenario.partials):
                revision += 1
                events.append(
                    _transcript(
                        start.context,
                        utterance_id,
                        revision,
                        self.model.scenario.partials[partial_index],
                        is_final=False,
                    )
                )
                partial_index += 1
            # 产出最终结果（is_final=True），文本为剧本中的 final。
            revision += 1
            events.append(
                _transcript(
                    start.context,
                    utterance_id,
                    revision,
                    self.model.scenario.final,
                    is_final=True,
                )
            )
            # 产出语音结束边界事件。
            revision += 1
            events.append(
                _boundary(
                    start.context,
                    utterance_id,
                    revision,
                    asr_pb2.SpeechBoundary.SPEECH_END,
                    self.model.scenario.speech_end_ms,
                )
            )
            speech_active = False
            silence_frames = 0
            return events

        # ---- 主循环：逐条处理客户端发来的请求 ----
        async for request in iterator:
            kind = request.WhichOneof("message")
            # start 只能出现一次（首条），重复出现即拒绝。
            if kind == "start":
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "duplicate ASR start")
            # control 消息：处理取消 / 流结束。
            if kind == "control":
                # CANCEL：立即静默结束响应流（不产出任何收尾事件）。
                if request.control.type == asr_pb2.AsrControl.CANCEL:
                    return
                # END_OF_STREAM：客户端表示不会再发送音频。若只有音频但从未
                # 开始语音段（VAD 未触发），则补一个语音段；然后正常收尾。
                if request.control.type == asr_pb2.AsrControl.END_OF_STREAM:
                    if not speech_active and saw_audio and utterance_index == 0:
                        yield await begin_utterance()
                    if speech_active:
                        for event in await finish_utterance():
                            yield event
                    return
                continue
            # 其它 oneof 分支（audio 之外）一律拒绝。
            if kind != "audio":
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "ASR audio is required")
            chunk = request.audio
            # 逐帧强校验：格式、长度、序号连续性与时间戳连续性。
            try:
                _validate_chunk(chunk, expected_sequence, expected_timestamp)
            except ValueError as error:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
            # 校验通过后推进期望的序号 / 时间戳。
            expected_sequence += 1
            expected_timestamp += ASR_SAMPLES_PER_FRAME
            saw_audio = True
            # mock VAD：以本帧峰值是否达到阈值判断"有语音 / 静音"。
            is_speech = _peak(chunk.pcm) >= SPEECH_PEAK_THRESHOLD
            if is_speech:
                # 有语音：清零静音计数；若尚不在语音段内则开启新段；
                # 每帧至多吐出一个中间结果（剧本驱动）。
                silence_frames = 0
                if not speech_active:
                    yield await begin_utterance()
                if partial_index < len(self.model.scenario.partials):
                    revision += 1
                    yield _transcript(
                        start.context,
                        utterance_id,
                        revision,
                        self.model.scenario.partials[partial_index],
                        is_final=False,
                    )
                    partial_index += 1
            elif speech_active:
                # 静音帧：累积静音计数，连续达到阈值即结束当前语音段。
                silence_frames += 1
                if silence_frames >= SILENCE_FRAMES_TO_FINAL:
                    for event in await finish_utterance():
                        yield event

        # ---- 流自然结束（客户端未发 END_OF_STREAM）时的兜底收尾 ----
        # 规则与 control 分支一致：有音频但 VAD 未触发过则补一个语音段。
        if not speech_active and saw_audio and utterance_index == 0:
            yield await begin_utterance()
        # 仍处于语音段中则完成收尾事件序列。
        if speech_active:
            for event in await finish_utterance():
                yield event


def _validate_format(fmt: common_pb2.AudioFormat) -> None:
    """校验请求的音频格式描述是否为本 mock 唯一支持的格式。"""
    if (
        fmt.encoding != common_pb2.AudioFormat.PCM_S16LE
        or fmt.sample_rate_hz != 16_000
        or fmt.channels != 1
        or fmt.frame_duration_ms != 20
    ):
        raise ValueError("ASR input must be 16 kHz mono PCM_S16LE with 20 ms frames")


def _validate_chunk(chunk: common_pb2.AudioChunk, sequence: int, timestamp: int) -> None:
    """逐帧校验：格式、帧长、序号与时间戳都必须与期望值严格一致。"""
    _validate_format(chunk.format)
    if len(chunk.pcm) != ASR_BYTES_PER_FRAME:
        raise ValueError("ASR PCM frame must contain exactly 20 ms")
    if chunk.sequence != sequence:
        raise ValueError(f"ASR sequence must be contiguous: expected {sequence}")
    if chunk.media_timestamp_samples != timestamp:
        raise ValueError("ASR media timestamp must be continuous")


def _peak(pcm: bytes) -> int:
    """计算一帧 PCM 的峰值（所有采样点绝对值的最大值），用于 mock VAD 判定。"""
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    return max((abs(value) for value in samples), default=0)


def _transcript(context, utterance_id: str, revision: int, text: str, *, is_final: bool):
    """构造一条文本（中间/最终）事件：Transcript 负载 + 置信度 1.0。"""
    return asr_pb2.AsrStreamEvent(
        context=context,
        utterance_id=utterance_id,
        revision=revision,
        transcript=asr_pb2.Transcript(text=text, is_final=is_final, confidence=1.0),
    )


def _boundary(context, utterance_id: str, revision: int, kind: int, at_ms: int):
    """构造一条语音边界事件：SpeechBoundary 负载（开始/结束 + 媒体时刻）。"""
    return asr_pb2.AsrStreamEvent(
        context=context,
        utterance_id=utterance_id,
        revision=revision,
        speech_boundary=asr_pb2.SpeechBoundary(type=kind, at_ms=at_ms),
    )


async def main() -> None:
    """加载配置并启动 gRPC 服务；入口函数，供 __main__ 调用。"""
    # 定位仓库根目录（本文件位于 services/asr_service/src/asr_service/ 下，
    # 向上 4 级即仓库根），默认读取 dev-wsl-mock 开发配置。
    root = Path(__file__).parents[4]
    config = load_config(
        os.environ.get("AVASTACK_CONFIG", str(root / "config/profiles/dev-wsl-mock.yaml"))
    )
    servicer = AsrServicer()

    # 注册回调：把本 servicer 挂到 gRPC 服务器上。
    def register(server: grpc.aio.Server) -> None:
        asr_pb2_grpc.add_AsrServiceServicer_to_server(servicer, server)

    # 启动 gRPC 服务：绑定地址默认取自调度器配置中的 asr 绑定项，
    # 也支持通过环境变量 AVASTACK_BIND 覆盖（便于本地联调）。
    await serve_grpc(
        bind=os.environ.get("AVASTACK_BIND", config.scheduler.bindings.asr),
        service_name="avastack.v1.AsrService",
        register=register,
    )


# 脚本直接运行时启动异步主流程。
if __name__ == "__main__":
    asyncio.run(main())
