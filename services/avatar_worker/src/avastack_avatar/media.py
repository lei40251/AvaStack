from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from fractions import Fraction

from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from av import AudioFrame, AudioResampler, VideoFrame
from avastack.v1 import common_pb2
from avastack_common.errors import AvaStackError, ErrorCode
from livekit import rtc


# ---------------------------------------------------------------------------
# 媒体传输适配层：为 Avatar 提供 aiortc（直连）与 LiveKit 两套互斥的后端。
# ---------------------------------------------------------------------------
# 本模块负责"媒体传输"本身（与架构规则对齐：Avatar 拥有媒体传输）：
#   * 输出轨道：PcmOutputTrack 把会话最终播放的 PCM（任意采样率）重采样到
#     48 kHz 后按 20 ms 帧送入 WebRTC / LiveKit；TestVideoTrack 提供 15 fps
#     的确定性测试图案（无模型推理）；
#   * 输入轨道：接收远端（浏览器 / 控制者）麦克风音频，重采样到 16 kHz
#     标准输入后逐帧交给 input_handler（即 AudioRouter.handle_pcm）；
#   * 两个适配器（AiortcMediaAdapter / LiveKitMediaAdapter）接口一致，
#     由配置选择其一：aiortc 直连为默认，LiveKit 为互斥 profile。
# ---------------------------------------------------------------------------
class TestVideoTrack(VideoStreamTrack):
    """Deterministic 640x360/15fps YUV test pattern without model inference."""

    def __init__(self) -> None:
        super().__init__()
        # 初始 PTS 为 -6000（90 kHz 时基），首个 recv 后变为 0。
        self._pts = -6_000

    async def recv(self) -> VideoFrame:
        # 每 1/15 秒产出一帧，模拟 15 fps 的摄像头节奏。
        await asyncio.sleep(1 / 15)
        # PTS 每帧递增 6000（90 kHz 时基下恰为 1/15 秒）。
        self._pts += 6_000
        frame = VideoFrame(width=640, height=360, format="yuv420p")
        # 亮度在 64..191 之间循环，生成可辨识的灰度测试图案。
        shade = 64 + ((self._pts // 6_000) % 128)
        # Y / U / V 三平面分别填充常量值，构成确定的 yuv420p 测试帧。
        frame.planes[0].update(bytes([shade]) * frame.planes[0].buffer_size)
        frame.planes[1].update(bytes([96]) * frame.planes[1].buffer_size)
        frame.planes[2].update(bytes([160]) * frame.planes[2].buffer_size)
        frame.pts = self._pts
        # 90 kHz 时基是 WebRTC 视频的标准时钟。
        frame.time_base = Fraction(1, 90_000)
        return frame


class TestAudioTrack(AudioStreamTrack):
    """48 kHz 单声道静音测试音轨：以恒定 0.02s 间隔产出全零帧。"""
    def __init__(self) -> None:
        super().__init__()
        # PTS 以 48 kHz 采样点计数，从 0 开始。
        self._pts = 0

    async def recv(self) -> AudioFrame:
        # 每 0.02 秒（20 ms）产出一帧，模拟 48 kHz 的音频节奏。
        await asyncio.sleep(0.02)
        # 每帧 960 采样 = 20 ms @ 48 kHz。
        samples = 960
        frame = AudioFrame(format="s16", layout="mono", samples=samples)
        frame.sample_rate = 48_000
        frame.pts = self._pts
        frame.time_base = Fraction(1, 48_000)
        # 填充全零（静音），只提供稳定的时钟节奏。
        frame.planes[0].update(b"\x00" * frame.planes[0].buffer_size)
        self._pts += samples
        return frame


class PcmOutputTrack(AudioStreamTrack):
    """Bounded 48 kHz WebRTC output fed by the Session's final playback PCM."""

    def __init__(self) -> None:
        super().__init__()
        # 有界队列（100 帧）缓冲待发送 PCM；队列满时丢弃最旧帧（见 push_pcm）。
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        # 按输入采样率缓存重采样器，避免每帧重建。
        self._resamplers: dict[int, AudioResampler] = {}
        # 重采样后尚未按帧切分的字节缓冲。
        self._pending = bytearray()
        # 输出 PTS（48 kHz 采样点计数）。
        self._pts = 0

    async def push_pcm(self, pcm: bytes, *, sample_rate_hz: int) -> None:
        """把会话最终播放的 PCM 写入输出轨道（按需重采样到 48 kHz）。

        校验 PCM 非空且为偶数长度（S16LE 每采样 2 字节）；用缓存的
        AudioResampler 把任意输入采样率重采样到 48 kHz，按 960 采样
        （20 ms）切帧写入有界队列；队列满时丢弃最旧帧（背压策略）。
        """
        # S16LE 校验：非空且字节数为偶数。
        if not pcm or len(pcm) % 2:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "PCM must contain S16LE samples")
        frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.sample_rate = sample_rate_hz
        frame.planes[0].update(pcm)
        # 按输入采样率缓存重采样器：首次创建，后续复用。
        resampler = self._resamplers.setdefault(
            sample_rate_hz,
            AudioResampler(format="s16", layout="mono", rate=48_000),
        )
        for output in resampler.resample(frame):
            self._pending.extend(bytes(output.planes[0])[: output.samples * 2])
        # 以 20 ms @ 48 kHz 的 960 采样（1920 字节）为单位切帧。
        frame_bytes = 960 * 2
        while len(self._pending) >= frame_bytes:
            value = bytes(self._pending[:frame_bytes])
            del self._pending[:frame_bytes]
            # 队列满：丢弃最旧帧（不阻塞推流方，保持实时性）。
            if self._queue.full():
                self._queue.get_nowait()
            self._queue.put_nowait(value)

    async def recv(self) -> AudioFrame:
        """WebRTC 拉取一帧输出：优先取队列，超时（20 ms）则发静音。

        超时填充 1920 字节全零，保证即使没有新 PCM 也维持连续的时钟。
        """
        try:
            # 最多等 20 ms；拿不到新数据就发一帧静音维持时钟。
            pcm = await asyncio.wait_for(self._queue.get(), timeout=0.02)
        except TimeoutError:
            pcm = b"\0" * 1_920
        frame = AudioFrame(format="s16", layout="mono", samples=960)
        frame.sample_rate = 48_000
        frame.pts = self._pts
        frame.time_base = Fraction(1, 48_000)
        frame.planes[0].update(pcm)
        self._pts += 960
        return frame

    async def interrupt(self) -> None:
        """清空待发送缓冲与队列：打断后旧音频立即停止播放。"""
        self._pending.clear()
        while not self._queue.empty():
            self._queue.get_nowait()


class AiortcMediaAdapter:
    """基于 aiortc 的 WebRTC 媒体适配器（直连模式，默认开发 profile）。

    职责：
      * 为每个会话维护一个 RTCPeerConnection 与一对输出轨道
        （PcmOutputTrack 音频 + TestVideoTrack 视频）；
      * 处理 SDP offer / answer 协商（仅接受 offer 类型的远端描述）；
      * 接收远端音频轨道（麦克风），重采样到 16 kHz 后交给
        input_handler 回调（默认 profile 下即 AudioRouter.handle_pcm）；
      * 提供 push_audio / interrupt / close 等面向上层服务的操作。
    """
    def __init__(
        self,
        input_handler: Callable[[str, bytes], Awaitable[None]] | None = None,
    ) -> None:
        # 会话 ID -> RTCPeerConnection / PcmOutputTrack 的映射。
        self._peers: dict[str, RTCPeerConnection] = {}
        self._outputs: dict[str, PcmOutputTrack] = {}
        # 轨道消费后台任务集合（用于退出时统一取消）。
        self._track_tasks: set[asyncio.Task[None]] = set()
        # 16 kHz 麦克风上行回调（由 AudioRouter 提供）。
        self._input_handler = input_handler

    def set_input_handler(self, handler: Callable[[str, bytes], Awaitable[None]]) -> None:
        """设置麦克风上行回调：``handler(session_id, pcm_16k)``。"""
        self._input_handler = handler

    async def negotiate(self, session_id: str, *, sdp_type: str, sdp: str) -> tuple[str, str]:
        """处理一次 SDP 协商，返回 (answer_type, answer_sdp)。

        仅接受 offer；若该会话已有旧连接则先关闭（重新协商语义）。
        协商成功后注册轨道消费任务与连接状态回调，返回本端 answer。
        """
        if sdp_type != "offer":
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "aiortc expects an SDP offer")
        # 重新协商：关闭并替换该会话的旧连接。
        old = self._peers.pop(session_id, None)
        if old is not None:
            await old.close()
        peer = RTCPeerConnection()
        self._peers[session_id] = peer
        output = PcmOutputTrack()
        self._outputs[session_id] = output
        # 本端发布两条轨道：音频（PCM 输出）与视频（测试图案）。
        peer.addTrack(output)
        peer.addTrack(TestVideoTrack())

        # 远端轨道到达（如浏览器麦克风）：异步消费并交给 input_handler。
        @peer.on("track")
        def on_track(track) -> None:
            task = asyncio.create_task(
                self._consume_track(session_id, track), name=f"mic-{session_id}"
            )
            self._track_tasks.add(task)
            task.add_done_callback(self._track_tasks.discard)

        # 连接失败 / 关闭时清理对端，避免悬挂连接。
        @peer.on("connectionstatechange")
        async def on_connection_state_change() -> None:
            if peer.connectionState in {"failed", "closed"}:
                await peer.close()
                if self._peers.get(session_id) is peer:
                    self._peers.pop(session_id, None)

        # 完成 offer / answer 握手：设置远端描述、生成并设置本端 answer。
        await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))
        answer = await peer.createAnswer()
        await peer.setLocalDescription(answer)
        local = peer.localDescription
        if local is None:
            raise AvaStackError(ErrorCode.INTERNAL, "aiortc did not produce a local description")
        return local.type, local.sdp

    async def close(self, session_id: str) -> None:
        """关闭单个会话：关闭对端连接并停止输出轨道。"""
        peer = self._peers.pop(session_id, None)
        if peer is not None:
            await peer.close()
        output = self._outputs.pop(session_id, None)
        if output is not None:
            output.stop()

    async def push_audio(self, session_id: str, pcm: bytes, *, sample_rate_hz: int) -> None:
        """把最终播放 PCM 推送到指定会话的输出轨道（无会话则忽略）。"""
        output = self._outputs.get(session_id)
        if output is not None:
            await output.push_pcm(pcm, sample_rate_hz=sample_rate_hz)

    async def interrupt(self, session_id: str) -> None:
        """打断指定会话的输出：清空其待播放缓冲（无会话则忽略）。"""
        output = self._outputs.get(session_id)
        if output is not None:
            await output.interrupt()

    async def close_all(self) -> None:
        """关闭全部会话的连接、输出轨道与轨道消费任务（服务退出时调用）。"""
        await asyncio.gather(
            *(peer.close() for peer in self._peers.values()), return_exceptions=True
        )
        self._peers.clear()
        for output in self._outputs.values():
            output.stop()
        self._outputs.clear()
        for task in tuple(self._track_tasks):
            task.cancel()
        await asyncio.gather(*self._track_tasks, return_exceptions=True)

    async def _consume_track(self, session_id: str, track) -> None:
        """消费一条远端音视频轨道。

        非音频轨道（或无 input_handler）直接丢弃帧直到轨道结束；音频轨道
        重采样到 16 kHz 单声道，攒满 640 采样（20 ms）即调用
        ``input_handler(session_id, pcm)`` 上送。任何异常都静默结束任务。
        """
        # 只处理音频轨道且必须配置了输入回调，否则吞掉帧即可。
        if track.kind != "audio" or self._input_handler is None:
            try:
                while True:
                    await track.recv()
            except Exception:
                return
        # 远端采样率统一重采样到 16 kHz（会话标准输入）。
        resampler = AudioResampler(format="s16", layout="mono", rate=16_000)
        pending = bytearray()
        try:
            while True:
                frame = await track.recv()
                for output in resampler.resample(frame):
                    pending.extend(bytes(output.planes[0])[: output.samples * 2])
                # 640 采样 = 20 ms @ 16 kHz：攒够一帧就上送。
                while len(pending) >= 640:
                    pcm = bytes(pending[:640])
                    del pending[:640]
                    await self._input_handler(session_id, pcm)
        except Exception:
            return


class LiveKitMediaAdapter:
    """基于 LiveKit SDK 的媒体适配器（LiveKit 开发 profile，与 aiortc 互斥）。

    LiveKit 通过其 SDK 自行管理 ICE / 房间，因此本适配器不接受 SDP 转发
    （negotiate 直接抛 FAILED_PRECONDITION），而是：
      * create_session：加入房间、发布本地音频 / 视频轨道、订阅控制者音频；
      * push_audio：把最终播放 PCM 重采样到 48 kHz 后 capture 到音频源；
      * 通过 track_subscribed 事件把控制者麦克风 16 kHz 数据交给
        input_handler（即 AudioRouter.handle_pcm）。
    """
    def __init__(
        self,
        input_handler: Callable[[str, bytes], Awaitable[None]] | None = None,
    ) -> None:
        # 会话 ID -> LiveKit 会话内部状态。
        self._sessions: dict[str, _LiveKitSession] = {}
        # 16 kHz 麦克风上行回调（由 AudioRouter 提供）。
        self._input_handler = input_handler

    def set_input_handler(self, handler: Callable[[str, bytes], Awaitable[None]]) -> None:
        """设置麦克风上行回调：``handler(session_id, pcm_16k)``。"""
        self._input_handler = handler

    async def create_session(self, session_id: str, join: common_pb2.LiveKitJoin) -> None:
        """创建并加入一次 LiveKit 媒体会话（幂等：已存在则直接返回）。

        需要完整的加入绑定（ws_url / room_name / participant_token），缺失时
        抛 INVALID_ARGUMENT。加入成功后发布音频与视频轨道，并订阅控制者
        （controller）的音频轨道用于上行输入。
        """
        # 加入绑定必须完整，否则无法建连。
        if not join.ws_url or not join.room_name or not join.participant_token:
            raise AvaStackError(ErrorCode.INVALID_ARGUMENT, "LiveKit join binding is required")
        if session_id in self._sessions:
            return
        # 创建房间、音频源（48 kHz 单声道）与视频源（640x360）。
        room = rtc.Room()
        audio_source = rtc.AudioSource(48_000, 1, queue_size_ms=1_000)
        video_source = rtc.VideoSource(640, 360)
        session = _LiveKitSession(
            room=room,
            audio_source=audio_source,
            video_source=video_source,
            controller_identity=join.controller_identity,
        )
        self._sessions[session_id] = session

        # 订阅事件：只消费"控制者"的音频轨道（麦克风上行）。
        @room.on("track_subscribed")
        def on_track_subscribed(track, publication, participant) -> None:
            del publication
            if (
                track.kind != rtc.TrackKind.KIND_AUDIO
                or participant.identity != session.controller_identity
            ):
                return
            task = asyncio.create_task(
                self._consume_livekit_audio(session_id, track),
                name=f"livekit-mic-{session_id}",
            )
            session.tasks.add(task)
            task.add_done_callback(session.tasks.discard)

        # ---- 连接与发布：任一环节失败则清理已创建资源后重新抛出。
        try:
            # 建立房间连接（自动订阅远端轨道）。
            await room.connect(
                join.ws_url,
                join.participant_token,
                rtc.RoomOptions(auto_subscribe=True),
            )
            # 发布本地音频轨道（标记为麦克风来源）——这是 Avatar 的输出。
            audio_track = rtc.LocalAudioTrack.create_audio_track("avatar-audio", audio_source)
            audio_options = rtc.TrackPublishOptions()
            audio_options.source = rtc.TrackSource.SOURCE_MICROPHONE
            await room.local_participant.publish_track(audio_track, audio_options)
            # 发布本地视频轨道（标记为摄像头来源）——测试图案输出。
            video_track = rtc.LocalVideoTrack.create_video_track("avatar-video", video_source)
            video_options = rtc.TrackPublishOptions()
            video_options.source = rtc.TrackSource.SOURCE_CAMERA
            await room.local_participant.publish_track(video_track, video_options)
            # 启动 15 fps 测试视频推流任务。
            task = asyncio.create_task(
                self._publish_test_video(session_id), name=f"livekit-video-{session_id}"
            )
            session.tasks.add(task)
            task.add_done_callback(session.tasks.discard)
        # 任一环节失败：移除会话记录并释放资源后向上抛出。
        except Exception:
            self._sessions.pop(session_id, None)
            await room.disconnect()
            await audio_source.aclose()
            await video_source.aclose()
            raise

    async def negotiate(self, session_id: str, *, sdp_type: str, sdp: str) -> tuple[str, str]:
        """LiveKit 不使用 SDP 转发：直接抛出 FAILED_PRECONDITION。"""
        raise AvaStackError(
            ErrorCode.FAILED_PRECONDITION,
            "LiveKit profile owns ICE through its SDK and does not accept SDP forwarding",
        )

    async def close(self, session_id: str) -> None:
        """关闭会话：取消任务、断连房间、释放音视频源。"""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        for task in tuple(session.tasks):
            task.cancel()
        await asyncio.gather(*session.tasks, return_exceptions=True)
        await session.room.disconnect()
        await session.audio_source.aclose()
        await session.video_source.aclose()

    async def push_audio(self, session_id: str, pcm: bytes, *, sample_rate_hz: int) -> None:
        """把最终播放 PCM 写入 LiveKit 音频源（重采样到 48 kHz 后 capture）。

        会话不存在时抛 NOT_FOUND；按 960 采样（20 ms @ 48 kHz）切帧，
        依次 capture_frame 交给 rtc.AudioSource 发送。
        """
        session = self._sessions.get(session_id)
        if session is None:
            raise AvaStackError(ErrorCode.NOT_FOUND, "LiveKit media session not found")
        frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.sample_rate = sample_rate_hz
        frame.planes[0].update(pcm)
        # 按输入采样率缓存重采样器：首次创建，后续复用。
        resampler = session.resamplers.setdefault(
            sample_rate_hz,
            AudioResampler(format="s16", layout="mono", rate=48_000),
        )
        for output in resampler.resample(frame):
            session.pending.extend(bytes(output.planes[0])[: output.samples * 2])
        # 以 20 ms @ 48 kHz 的 960 采样（1920 字节）为单位切帧并 capture。
        frame_bytes = 960 * 2
        while len(session.pending) >= frame_bytes:
            value = bytes(session.pending[:frame_bytes])
            del session.pending[:frame_bytes]
            await session.audio_source.capture_frame(rtc.AudioFrame(value, 48_000, 1, 960))

    async def interrupt(self, session_id: str) -> None:
        """打断：清空待发送缓冲并清空音频源队列，停止旧音频。"""
        session = self._sessions.get(session_id)
        if session is not None:
            session.pending.clear()
            session.audio_source.clear_queue()

    async def close_all(self) -> None:
        """关闭全部会话（服务退出时调用）。"""
        for session_id in tuple(self._sessions):
            await self.close(session_id)

    async def _consume_livekit_audio(self, session_id: str, track) -> None:
        """消费控制者的音频轨道：16 kHz 单声道 20 ms 帧流，逐帧交给 input_handler。"""
        stream = rtc.AudioStream(
            track,
            sample_rate=16_000,
            num_channels=1,
            frame_size_ms=20,
            capacity=50,
        )
        try:
            async for event in stream:
                if self._input_handler is not None:
                    await self._input_handler(session_id, bytes(event.frame.data))
        finally:
            await stream.aclose()

    async def _publish_test_video(self, session_id: str) -> None:
        """以 15 fps 循环推流灰度渐变测试图案（I420，640x360），无模型推理。"""
        session = self._sessions[session_id]
        frame_index = 0
        while True:
            shade = 64 + frame_index % 128
            y_plane = bytes([shade]) * (640 * 360)
            u_plane = bytes([96]) * (320 * 180)
            v_plane = bytes([160]) * (320 * 180)
            frame = rtc.VideoFrame(
                640,
                360,
                rtc.VideoBufferType.I420,
                y_plane + u_plane + v_plane,
            )
            session.video_source.capture_frame(frame)
            frame_index += 1
            await asyncio.sleep(1 / 15)


@dataclass(slots=True)
class _LiveKitSession:
    """单次 LiveKit 媒体会话的内部状态聚合。

    ``room`` 为房间连接；``audio_source`` / ``video_source`` 为本地媒体源；
    ``controller_identity`` 用于过滤订阅的音频来源；``tasks`` 追踪后台任务；
    ``resamplers`` 缓存按输入采样率创建的重采样器；``pending`` 缓存重采样后
    尚未按帧切分的字节。
    """
    room: rtc.Room
    audio_source: rtc.AudioSource
    video_source: rtc.VideoSource
    controller_identity: str
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    resamplers: dict[int, AudioResampler] = field(default_factory=dict)
    pending: bytearray = field(default_factory=bytearray)
