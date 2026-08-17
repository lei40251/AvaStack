from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from fractions import Fraction

from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from av import AudioFrame, AudioResampler, VideoFrame
from livekit import rtc
from xavatar.v1 import common_pb2
from xavatar_common.errors import ErrorCode, XAvatarError


class TestVideoTrack(VideoStreamTrack):
    """Deterministic 640x360/15fps YUV test pattern without model inference."""

    def __init__(self) -> None:
        super().__init__()
        self._pts = -6_000

    async def recv(self) -> VideoFrame:
        await asyncio.sleep(1 / 15)
        self._pts += 6_000
        frame = VideoFrame(width=640, height=360, format="yuv420p")
        shade = 64 + ((self._pts // 6_000) % 128)
        frame.planes[0].update(bytes([shade]) * frame.planes[0].buffer_size)
        frame.planes[1].update(bytes([96]) * frame.planes[1].buffer_size)
        frame.planes[2].update(bytes([160]) * frame.planes[2].buffer_size)
        frame.pts = self._pts
        frame.time_base = Fraction(1, 90_000)
        return frame


class TestAudioTrack(AudioStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self._pts = 0

    async def recv(self) -> AudioFrame:
        await asyncio.sleep(0.02)
        samples = 960
        frame = AudioFrame(format="s16", layout="mono", samples=samples)
        frame.sample_rate = 48_000
        frame.pts = self._pts
        frame.time_base = Fraction(1, 48_000)
        frame.planes[0].update(b"\x00" * frame.planes[0].buffer_size)
        self._pts += samples
        return frame


class PcmOutputTrack(AudioStreamTrack):
    """Bounded 48 kHz WebRTC output fed by the Session's final playback PCM."""

    def __init__(self) -> None:
        super().__init__()
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        self._resamplers: dict[int, AudioResampler] = {}
        self._pending = bytearray()
        self._pts = 0

    async def push_pcm(self, pcm: bytes, *, sample_rate_hz: int) -> None:
        if not pcm or len(pcm) % 2:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "PCM must contain S16LE samples")
        frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.sample_rate = sample_rate_hz
        frame.planes[0].update(pcm)
        resampler = self._resamplers.setdefault(
            sample_rate_hz,
            AudioResampler(format="s16", layout="mono", rate=48_000),
        )
        for output in resampler.resample(frame):
            self._pending.extend(bytes(output.planes[0])[: output.samples * 2])
        frame_bytes = 960 * 2
        while len(self._pending) >= frame_bytes:
            value = bytes(self._pending[:frame_bytes])
            del self._pending[:frame_bytes]
            if self._queue.full():
                self._queue.get_nowait()
            self._queue.put_nowait(value)

    async def recv(self) -> AudioFrame:
        try:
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
        self._pending.clear()
        while not self._queue.empty():
            self._queue.get_nowait()


class AiortcMediaAdapter:
    def __init__(
        self,
        input_handler: Callable[[str, bytes], Awaitable[None]] | None = None,
    ) -> None:
        self._peers: dict[str, RTCPeerConnection] = {}
        self._outputs: dict[str, PcmOutputTrack] = {}
        self._track_tasks: set[asyncio.Task[None]] = set()
        self._input_handler = input_handler

    def set_input_handler(self, handler: Callable[[str, bytes], Awaitable[None]]) -> None:
        self._input_handler = handler

    async def negotiate(self, session_id: str, *, sdp_type: str, sdp: str) -> tuple[str, str]:
        if sdp_type != "offer":
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "aiortc expects an SDP offer")
        old = self._peers.pop(session_id, None)
        if old is not None:
            await old.close()
        peer = RTCPeerConnection()
        self._peers[session_id] = peer
        output = PcmOutputTrack()
        self._outputs[session_id] = output
        peer.addTrack(output)
        peer.addTrack(TestVideoTrack())

        @peer.on("track")
        def on_track(track) -> None:
            task = asyncio.create_task(
                self._consume_track(session_id, track), name=f"mic-{session_id}"
            )
            self._track_tasks.add(task)
            task.add_done_callback(self._track_tasks.discard)

        @peer.on("connectionstatechange")
        async def on_connection_state_change() -> None:
            if peer.connectionState in {"failed", "closed"}:
                await peer.close()
                if self._peers.get(session_id) is peer:
                    self._peers.pop(session_id, None)

        await peer.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))
        answer = await peer.createAnswer()
        await peer.setLocalDescription(answer)
        local = peer.localDescription
        if local is None:
            raise XAvatarError(ErrorCode.INTERNAL, "aiortc did not produce a local description")
        return local.type, local.sdp

    async def close(self, session_id: str) -> None:
        peer = self._peers.pop(session_id, None)
        if peer is not None:
            await peer.close()
        output = self._outputs.pop(session_id, None)
        if output is not None:
            output.stop()

    async def push_audio(self, session_id: str, pcm: bytes, *, sample_rate_hz: int) -> None:
        output = self._outputs.get(session_id)
        if output is not None:
            await output.push_pcm(pcm, sample_rate_hz=sample_rate_hz)

    async def interrupt(self, session_id: str) -> None:
        output = self._outputs.get(session_id)
        if output is not None:
            await output.interrupt()

    async def close_all(self) -> None:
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
        if track.kind != "audio" or self._input_handler is None:
            try:
                while True:
                    await track.recv()
            except Exception:
                return
        resampler = AudioResampler(format="s16", layout="mono", rate=16_000)
        pending = bytearray()
        try:
            while True:
                frame = await track.recv()
                for output in resampler.resample(frame):
                    pending.extend(bytes(output.planes[0])[: output.samples * 2])
                while len(pending) >= 640:
                    pcm = bytes(pending[:640])
                    del pending[:640]
                    await self._input_handler(session_id, pcm)
        except Exception:
            return


class LiveKitMediaAdapter:
    def __init__(
        self,
        input_handler: Callable[[str, bytes], Awaitable[None]] | None = None,
    ) -> None:
        self._sessions: dict[str, _LiveKitSession] = {}
        self._input_handler = input_handler

    def set_input_handler(self, handler: Callable[[str, bytes], Awaitable[None]]) -> None:
        self._input_handler = handler

    async def create_session(self, session_id: str, join: common_pb2.LiveKitJoin) -> None:
        if not join.ws_url or not join.room_name or not join.participant_token:
            raise XAvatarError(ErrorCode.INVALID_ARGUMENT, "LiveKit join binding is required")
        if session_id in self._sessions:
            return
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

        try:
            await room.connect(
                join.ws_url,
                join.participant_token,
                rtc.RoomOptions(auto_subscribe=True),
            )
            audio_track = rtc.LocalAudioTrack.create_audio_track("avatar-audio", audio_source)
            audio_options = rtc.TrackPublishOptions()
            audio_options.source = rtc.TrackSource.SOURCE_MICROPHONE
            await room.local_participant.publish_track(audio_track, audio_options)
            video_track = rtc.LocalVideoTrack.create_video_track("avatar-video", video_source)
            video_options = rtc.TrackPublishOptions()
            video_options.source = rtc.TrackSource.SOURCE_CAMERA
            await room.local_participant.publish_track(video_track, video_options)
            task = asyncio.create_task(
                self._publish_test_video(session_id), name=f"livekit-video-{session_id}"
            )
            session.tasks.add(task)
            task.add_done_callback(session.tasks.discard)
        except Exception:
            self._sessions.pop(session_id, None)
            await room.disconnect()
            await audio_source.aclose()
            await video_source.aclose()
            raise

    async def negotiate(self, session_id: str, *, sdp_type: str, sdp: str) -> tuple[str, str]:
        raise XAvatarError(
            ErrorCode.FAILED_PRECONDITION,
            "LiveKit profile owns ICE through its SDK and does not accept SDP forwarding",
        )

    async def close(self, session_id: str) -> None:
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
        session = self._sessions.get(session_id)
        if session is None:
            raise XAvatarError(ErrorCode.NOT_FOUND, "LiveKit media session not found")
        frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.sample_rate = sample_rate_hz
        frame.planes[0].update(pcm)
        resampler = session.resamplers.setdefault(
            sample_rate_hz,
            AudioResampler(format="s16", layout="mono", rate=48_000),
        )
        for output in resampler.resample(frame):
            session.pending.extend(bytes(output.planes[0])[: output.samples * 2])
        frame_bytes = 960 * 2
        while len(session.pending) >= frame_bytes:
            value = bytes(session.pending[:frame_bytes])
            del session.pending[:frame_bytes]
            await session.audio_source.capture_frame(rtc.AudioFrame(value, 48_000, 1, 960))

    async def interrupt(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is not None:
            session.pending.clear()
            session.audio_source.clear_queue()

    async def close_all(self) -> None:
        for session_id in tuple(self._sessions):
            await self.close(session_id)

    async def _consume_livekit_audio(self, session_id: str, track) -> None:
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
    room: rtc.Room
    audio_source: rtc.AudioSource
    video_source: rtc.VideoSource
    controller_identity: str
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    resamplers: dict[int, AudioResampler] = field(default_factory=dict)
    pending: bytearray = field(default_factory=bytearray)
