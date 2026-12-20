"""SIP RTP/SRTP loopback through the same long-lived ASR path as WebRTC."""

import asyncio
import audioop
import base64
import math
import secrets
import socket
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pylibsrtp

from studio.session.session_manager import SessionManager
from studio.sip.media import SipMedia


def tone(rate, hz, samples):
    return b"".join(struct.pack("<h", int(8000 * math.sin(math.tau * hz * i / rate)))
                    for i in range(samples))


class SipMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_rtp_conversation(self):
        await self.verify_conversation(secure=False)

    async def test_srtp_conversation(self):
        await self.verify_conversation(secure=True)

    async def verify_conversation(self, *, secure):
        loop = asyncio.get_running_loop()
        submitted = []
        heard = asyncio.Event()

        async def recognize(audio, session_id, on_segment):
            while (pcm := await audio.get()) is not None:
                if not heard.is_set() and audioop.rms(pcm, 2) > 1000:
                    heard.set()
                    on_segment({"index": 0, "slice_type": 2, "text": "你好"})

        async def reply(text, trace):
            submitted.append(text)
            return text

        async def speak(text, trace, on_pcm):
            pcm = tone(22050, 800, 11025)
            on_pcm(pcm)
            return pcm

        with TemporaryDirectory() as directory, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
            client.bind(("127.0.0.1", 0))
            client.setblocking(False)
            control.bind(("127.0.0.1", 0))
            remote_key = secrets.token_bytes(30) if secure else None
            settings = SimpleNamespace(sip_peer="127.0.0.1", sip_bind="127.0.0.1", pcma_plc=True,
                                       tts_sample_rate=22050, render_url="", tts_sentence_streaming=False,
                                       data_dir=Path(directory))
            offer = (0, client.getsockname()[1], control.getsockname()[1], 8,
                     ("1", remote_key) if secure else None)
            media = SipMedia(settings, "audio", offer)
            connection = SimpleNamespace(connected=True, rtp_snapshot=media.snapshot,
                                         close=media.close, trace_fields=lambda: {"transport": "sip"})
            providers = SimpleNamespace(asr=SimpleNamespace(stream_recognize=recognize),
                                        llm=SimpleNamespace(reply=reply),
                                        tts=SimpleNamespace(synthesize=speak))
            manager = SessionManager(1)
            session = manager.create(lambda: connection, providers, settings, video=False)
            media.task = asyncio.create_task(media.run(session))
            payload = audioop.lin2alaw(tone(8000, 400, 160), 2)
            if secure:
                policy = pylibsrtp.Policy
                sender = pylibsrtp.Session(policy(key=remote_key, ssrc_type=policy.SSRC_ANY_OUTBOUND))
                local_key = base64.b64decode(media.sdes.attribute.split("inline:")[1].strip())
                receiver = pylibsrtp.Session(policy(key=local_key, ssrc_type=policy.SSRC_ANY_INBOUND))
            returned = 0
            try:
                async with asyncio.timeout(5):
                    for index in range(160):
                        packet = struct.pack("!BBHII", 128, 8, index, index * 160, 123456) + payload
                        await loop.sock_sendto(client, sender.protect(packet) if secure else packet,
                                               media.sock.getsockname())
                        await asyncio.sleep(0.02)
                        while True:
                            try:
                                data = client.recv(2048)
                            except BlockingIOError:
                                break
                            if secure:
                                data = receiver.unprotect(data)
                            pcm = audioop.alaw2lin(data[12:], 2)
                            if audioop.rms(pcm, 2) > 300 and 28 <= audioop.cross(pcm, 2) <= 35:
                                returned += 1
                        if returned >= 10 and session.current_turn and not session.busy:
                            break
                self.assertTrue(heard.is_set())
                self.assertEqual(submitted, ["你好"])
                self.assertGreaterEqual(returned, 10)
                self.assertEqual(session.current_turn.trace.status, "complete")
                self.assertTrue(any(stat.get("packetsReceived", 0) for stat in await media.snapshot()))
            finally:
                await manager.close_all()
            self.assertIsNone(manager.get(session.id))
            self.assertTrue(session.asr_task.done())
