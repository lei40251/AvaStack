"""对话音频与视频渲染背压、断连和打断隔离。"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from av import VideoFrame

from studio.media.tracks import StudioTrack
from studio.renderer.protocol import PAIR_SECONDS, PCM_CHUNK_BYTES
from studio.renderer.reply_stream import RenderedReply, ReplyStream
from studio.session.session import Session


class ReplyStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnected_renderer_does_not_stall_audio(self):
        stream = ReplyStream(lead_slots=5)
        stream.exchange = AsyncMock(side_effect=ConnectionError)
        session = SimpleNamespace(id="test", reply_stream=stream, direct_stream=None,
                                  settings=SimpleNamespace(direct_render_url="ws://unused"),
                                  providers=SimpleNamespace(http=None))
        session._render_video = lambda: Session._render_video(session)
        reply = stream.reply = RenderedReply(Mock(identifier="first"), pcm=asyncio.Queue())
        chunks = [bytes([i]) * (2 * PCM_CHUNK_BYTES) for i in range(1, 9)]
        for chunk in [*chunks, None]:
            reply.pcm.put_nowait(chunk)
        track = StudioTrack(session, "audio", 16000)
        task = asyncio.create_task(Session.render_output(session))
        try:
            async with asyncio.timeout(3):
                frames = []
                while len(frames) < 2 * len(chunks):
                    frame = await track.recv()
                    data = bytes(frame.planes[0])[:PCM_CHUNK_BYTES]
                    if frames or any(data):
                        frames.append(data)
                await stream.play_to_end(reply)
            self.assertEqual(b"".join(frames), b"".join(chunks))
            self.assertGreater(stream.dropped, 0)
            self.assertEqual(stream.render_queue.qsize(), 1)
            stream.exchange.assert_awaited()
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_late_and_interrupted_frames_cannot_replace_current_picture(self):
        stream = ReplyStream(origin=asyncio.get_running_loop().time() - 5 * PAIR_SECONDS)
        reply = stream.reply = RenderedReply(Mock(identifier="first"))
        pcm = bytes(2 * PCM_CHUNK_BYTES)
        picture = VideoFrame(16, 16, "yuv420p")
        for slot in (1, 14, 15):
            stream.pairs[slot] = (pcm, None, reply)
        await stream.accept(pcm, picture, reply, False, 1)
        self.assertIsNone(stream.pairs[1][1])
        await stream.accept(pcm, picture, reply, False, 14)
        self.assertIs(stream.pairs[14][1], picture)
        self.assertIsNone(stream.pairs[15][1])
        stream.stop_reply(reply)
        stream.reply = RenderedReply(Mock(identifier="second"))
        await stream.accept(pcm, picture, reply, False, 15)
        self.assertFalse(stream.pairs)
        self.assertEqual(stream.dropped, 2)
