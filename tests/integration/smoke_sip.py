"""本机 PJSIP 信令与 aiortc RTP 回环，--trunk 使用真实模型。"""
import asyncio
import base64
import secrets
import pylibsrtp
import audioop
import math
import re
import socket
import os
import struct
import tempfile
import sys
import wave
from dataclasses import replace

import aiohttp
from studio.providers import ModelClients
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from studio.config import Settings
from studio.session.session_manager import SessionManager
from studio.sip.signaling import SipEndpoint

HOST = "127.0.0.1"


def udp():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((HOST, 0))
    sock.setblocking(False)
    return sock


def tone(rate, hz, samples):
    return b"".join(struct.pack("<h", int(8000 * math.sin(math.tau * hz * i / rate))) for i in range(samples))


async def main(http, trunk):
    secure = "--srtp" in sys.argv
    profile = "RTP/SAVP" if secure else "RTP/AVP"
    video = trunk and "--video" in sys.argv
    loop = asyncio.get_running_loop()
    heard = asyncio.Event()

    async def recognize(audio, identifier, segment):
        while (pcm := await audio.get()) is not None:
            if not heard.is_set() and audioop.rms(pcm, 2) > 1000:
                heard.set()
                segment({"index": 0, "slice_type": 2, "text": "测试"})

    async def reply(text, trace):
        return text

    async def speak(text, trace, on_pcm):
        pcm = tone(22050, 800, 11025)
        on_pcm(pcm)
        return pcm

    with tempfile.TemporaryDirectory() as tmp, udp() as signaling, udp() as media, udp() as screen, udp() as control:
        with udp() as reserved:
            dest = reserved.getsockname()
        settings = Settings(port=0, origin="", asr_url="", tts_url="", tts_sample_rate=22050, tts_speaker="",
                            render_url="", llm_url="", llm_model="", llm_key="", turn_url="", turn_secret="",
                            data_dir=Path(tmp), sip_port=dest[1], asr_session_streaming=True, sip_srtp=secure)
        providers = SimpleNamespace(
            asr=SimpleNamespace(stream_recognize=recognize),
            llm=SimpleNamespace(reply=reply),
            tts=SimpleNamespace(synthesize=speak),
        )
        if trunk:
            dest = (HOST, 15060)
            settings = replace(settings, sip_port=15062, asr_url="ws://127.0.0.1:29605",
                               tts_url="http://127.0.0.1:29606", tts_speaker="ZH",
                               llm_url="http://127.0.0.1:29607/v1", llm_model="qwen2.5-0.5b-instruct")
            if video:
                from aiortc.codecs.h264 import H264Decoder, h264_depayload
                from aiortc.jitterbuffer import JitterFrame
                from aiortc.rtp import RtpPacket
                settings = replace(settings, direct_render_url=os.environ["STUDIO_DIRECT_RENDER_URL"])
                decoder, encoded, pictures = H264Decoder(), bytearray(), []
                screen.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            providers = ModelClients(http, settings)
            with wave.open(str(Path(__file__).parents[1] / "fixtures/smoke-input.wav")) as source:
                assert source.getnchannels() == 1 and source.getsampwidth() == 2
                pcm, _ = audioop.ratecv(source.readframes(source.getnframes()), 2, 1, source.getframerate(), 8000, None)
            speech = bytes(8000) + pcm
        sessions = SessionManager(1)
        endpoint = SipEndpoint(settings, sessions, providers)
        endpoint.start()
        try:
            local = f"{HOST}:{signaling.getsockname()[1]}"
            uri = f"sip:8001@{HOST}:{dest[1]}"
            remote = f"<{uri}>"
            call_id = uuid4().hex

            async def send(method, body=""):
                raw = (f"{method} {uri} SIP/2.0\r\nVia: SIP/2.0/UDP {local};branch=z9hG4bK{uuid4().hex}\r\n"
                       f"From: <sip:test@{local}>;tag=caller\r\nTo: {remote}\r\nCall-ID: {call_id}\r\n"
                       f"CSeq: {2 if method == 'BYE' else 1} {method}\r\nMax-Forwards: 70\r\n"
                       f"Contact: <sip:test@{local}>\r\n")
                if body:
                    raw += "Content-Type: application/sdp\r\n"
                await loop.sock_sendto(signaling, (raw + f"Content-Length: {len(body)}\r\n\r\n" + body).encode(), dest)
                if method == "ACK":
                    return
                while True:
                    response = (await loop.sock_recvfrom(signaling, 8192))[0].decode()
                    if response.startswith("SIP/2.0 1"):
                        continue
                    assert response.startswith("SIP/2.0 200") and f" {method}\r\n" in response, response[:70]
                    return response

            offer = (f"v=0\r\no=test 1 1 IN IP4 {HOST}\r\ns=test\r\nc=IN IP4 {HOST}\r\nt=0 0\r\n"
                     f"m=audio {media.getsockname()[1]} RTP/AVP 8\r\na=rtpmap:8 PCMA/8000\r\na=sendrecv\r\n")
            if secure:
                key = secrets.token_bytes(30)
                tx = pylibsrtp.Session(pylibsrtp.Policy(key=key, ssrc_type=pylibsrtp.Policy.SSRC_ANY_OUTBOUND))
                offer = offer.replace("RTP/AVP", profile)
                offer += f"a=rtcp:{control.getsockname()[1]}\r\n"
                offer += "a=crypto:1 AES_CM_128_HMAC_SHA1_80 inline:" + base64.b64encode(key).decode() + "\r\n"
            if video:
                offer += (f"m=video {screen.getsockname()[1]} {profile} 102\r\na=rtpmap:102 H264/90000\r\n"
                          "a=fmtp:102 profile-level-id=42e01f;packetization-mode=1\r\na=recvonly\r\n")
                if secure:
                    offer += "a=crypto:1 AES_CM_128_HMAC_SHA1_80 inline:" + base64.b64encode(secrets.token_bytes(30)).decode() + "\r\n"
            async with asyncio.timeout(65 if trunk else 10):
                answer = await send("INVITE", offer)
                remote = re.search(r"(?im)^To:\s*([^\r\n]+)", answer)[1]
                port = int(re.search(rf"m=audio (\d+) {profile} 8\b", answer)[1])
                if secure:
                    keys = re.findall(r"(?m)^a=crypto:1 AES_CM_128_HMAC_SHA1_80 inline:(\S+)", answer)
                    assert len(set(keys)) == len(keys) == 1 + int(video), "SDES answer invalid"
                    inbound = [pylibsrtp.Session(pylibsrtp.Policy(key=base64.b64decode(k),
                               ssrc_type=pylibsrtp.Policy.SSRC_ANY_INBOUND)) for k in keys]
                if video:
                    assert re.search(rf"m=video [1-9]\d* {profile} 102\b", answer), "video rejected"
                else:
                    assert port and "m=video" not in answer
                await send("ACK")
                payload = audioop.lin2alaw(tone(8000, 400, 160), 2)
                returned = 0
                received = peak = 0
                sources = set()
                if trunk:
                    assert "freeswitch" in answer.lower(), answer[:90]
                for i in range(2900 if trunk else 110):
                    if trunk:
                        payload = audioop.lin2alaw(speech[i*320:(i+1)*320].ljust(320, b"\0"), 2)
                    pkt = struct.pack("!BBHII", 128, 8, i, i * 160, 123456) + payload
                    await loop.sock_sendto(media, tx.protect(pkt) if secure else pkt, (HOST, port))
                    await asyncio.sleep(0.02)
                    while True:
                        try:
                            data, source_addr = media.recvfrom(2048)
                        except BlockingIOError:
                            break
                        if data[1] & 127 == 8:
                            if secure:
                                data = inbound[0].unprotect(data)
                            sources.add((source_addr, int.from_bytes(data[8:12], "big")))
                            pcm = audioop.alaw2lin(data[12:], 2)
                            received += 1
                            peak = max(peak, audioop.rms(pcm, 2))
                            # 800 Hz 回应与 400 Hz 输入可区分，避免把回声算作成功。
                            if audioop.rms(pcm, 2) > 300 and (trunk or 28 <= audioop.cross(pcm, 2) <= 35):
                                returned += 1
                    while video:
                        try:
                            raw = screen.recvfrom(65535)[0]
                            chunk = RtpPacket.parse(inbound[1].unprotect(raw) if secure else raw)
                        except BlockingIOError:
                            break
                        if chunk.payload_type != 102:
                            continue
                        encoded.extend(h264_depayload(chunk.payload))
                        if chunk.marker:
                            frames = decoder.decode(JitterFrame(data=bytes(encoded), timestamp=chunk.timestamp))
                            encoded.clear()
                            for image in frames:
                                if image.height >= 640:
                                    pictures.append((image.width, image.height, chunk.timestamp))
                    if (trunk or returned >= 10) and i % 10 == 0 and any(Path(tmp).glob("*/*.json")):
                        break
                call, = endpoint.calls
                if secure:
                    from aiortc.rtp import RtcpPacket
                    packet, _ = await asyncio.wait_for(loop.sock_recvfrom(control, 8192), 3)
                    reports = RtcpPacket.parse(inbound[0].unprotect_rtcp(packet))
                    assert reports
                    print("SRTP authenticated, SRTCP", type(reports[0]).__name__)
                session = call.session
                key = session.id
                turn = session.current_turn
                stats = await call.rtp_snapshot()
                print("RTP", stats, "caller packets/peak RMS", received, peak)
                del call, session
                outbound, = [s for s in stats if s["kind"] == "audio" and s["type"] == "outbound-rtp"]
                assert sources == {((HOST, port), outbound["ssrc"])}, sources
                assert any(s.get("packetsReceived", 0) for s in stats), stats
                if trunk:
                    assert turn, "未识别到语音"
                    trace = turn.trace
                    print("ASR", trace.asr_preview, "LLM", trace.reply_preview, "PCMA voiced", returned)
                    assert trace.asr_preview and trace.reply_preview, trace.events[-3:]
                    if video:
                        times = {e["stage"]:e["ms"] for e in trace.events}
                        delta = times["media.video_first_voiced_pair"] - times["media.audio_first_voiced_pair"]
                        print("decoded", len(pictures), pictures[:1], "voiced pair offset ms", delta)
                        assert len(pictures) >= 10 and abs(delta) < 200
                assert (trunk or heard.is_set()) and returned >= 10, returned
                assert turn.trace.status == "complete", turn.trace.status
                await send("BYE")
                while key in sessions or endpoint.calls:
                    await asyncio.sleep(0.01)
                print(f"SIP 200/ACK, PCMA ({returned} voiced packets), BYE 200, released")
        finally:
            await sessions.close_all()
            await endpoint.stop()
        print("PJSIP stopped")


async def run():
    async with aiohttp.ClientSession() as http:
        await main(http, "--trunk" in sys.argv)


if __name__ == "__main__":
    asyncio.run(run())
