# 浏览器媒体修复结果检查脚本
# 结合保存的诊断和抓包核对协商、纠错与反馈结果，执行时需要相应测试产物
"""Verify browser-presented lost frames, independent parity repair and applied bitrate"""
import collections
import json
import os
import hashlib
import struct
from pathlib import Path
from aiortc.rtp import RtpPacket,HeaderExtensionsMap
from aiortc.sdp import SessionDescription
from studio.rtc.rtp_repair import red_unpack,FecCache

root=Path(os.getenv("EVIDENCE_DIR","/evidence"))
sessions=json.loads((root/os.getenv("SESSIONS_FILE","repair-browser-sessions.json")).read_text())
results=[]
for session in sessions:
    directory=root/"repair-browser"/session["session"]/"rtc"
    events=[json.loads(s) for s in (directory/"signaling.jsonl").read_text().splitlines()]
    description=SessionDescription.parse((directory/"answer.sdp").read_text())
    video=next(m for m in description.media if m.kind=="video")
    audio_media=next(m for m in description.media if m.kind=="audio")
    audio_red=next((c.payloadType for c in audio_media.rtp.codecs if c.mimeType=="audio/red"),None)
    primary=next(c.payloadType for c in video.rtp.codecs if c.mimeType=="video/"+session["video"])
    pts={c.mimeType:c.payloadType for c in video.rtp.codecs}
    red,ulp,flex=(pts.get(name) for name in ("video/red","video/ulpfec","video/flexfec-03"))
    mapping=HeaderExtensionsMap()
    mapping.configure(video.rtp)
    drops={(e["ssrc"],e["sequence"]) for e in events if e["event"]=="video.loss.injected"}
    frames=collections.defaultdict(list)
    cache=FecCache()
    originals={}
    restored=[]
    rtx_packets=0
    audio_originals={}
    raw=(directory/"media.pcapng").read_bytes()
    pos=0
    while pos<len(raw):
        kind,size=struct.unpack_from("<II",raw,pos)
        if kind==6:
            _,_,_,length,_=struct.unpack_from("<IIIII",raw,pos+8)
            network=raw[pos+28:pos+28+length]
            port=struct.unpack_from("!H",network,20)[0]
            if port==6004:
                incoming=RtpPacket.parse(network[28:])
                if incoming.payload and incoming.payload_type==audio_red:
                    _,payload,_=red_unpack(incoming.payload)
                    audio_originals[(incoming.ssrc,incoming.sequence_number)]=hashlib.sha256(payload).hexdigest()
            if port==5004:
                p=RtpPacket.parse(network[28:],mapping)
                missing=(p.ssrc,p.sequence_number) in drops
                codec=next((c for c in video.rtp.codecs if c.payloadType==p.payload_type),None)
                if codec and codec.mimeType=="video/rtx":rtx_packets+=1
                if p.payload_type==red:
                    pt,data,_=red_unpack(p.payload)
                    if pt==ulp:
                        if not missing:restored+=cache.add_fec(data,p.ssrc)
                        pos+=size
                        continue
                    p.payload_type,p.payload=pt,data
                if p.payload_type==primary:
                    frames[p.timestamp].append((p.sequence_number,missing,p.marker))
                    for field in ("abs_send_time","transport_sequence_number","transmission_offset"):
                        if getattr(p.extensions,field) is not None:setattr(p.extensions,field,0)
                    clean=p.serialize(mapping)
                    originals[(p.ssrc,p.sequence_number)]=clean
                    if not missing:
                        cache.add_media(p.ssrc,p.sequence_number,clean)
                        restored+=cache.recover()
                elif p.payload_type==flex and not missing:
                    restored+=cache.add_fec(p.payload,flex=True)
        pos+=size
    lost_frames={ts for ts,packets in frames.items() if len(packets)==1 and packets[0][1]}
    rendered=set(session["renderedRtp"])
    proven=lost_frames & rendered
    exact=all(originals.get((RtpPacket.parse(p).ssrc,RtpPacket.parse(p).sequence_number))==p for p in restored)
    closing=min((e["elapsed_ns"] for e in events if e["event"]=="dtls.statechange" and e.get("state")=="closed"),default=10**30)
    bad=[e for e in events if e["event"] in ("repair.packet.error","twcc.packet.error","audio.decoder.error","audio.fec.reset") or
         (e["event"]=="send.error" and e["elapsed_ns"]<closing)]
    encoded=[e["encoded_bitrate"] for e in events if e["event"]=="video.encoder.bitrate"]
    feedback=[e for e in events if e["event"]=="twcc.feedback.received"]
    red_events=[e for e in events if e["event"]=="red.recovered"]
    audio_drops={(e["ssrc"],e["sequence"]) for e in events if e["event"]=="audio.loss.injected"}
    red_matches=sum((e.get("ssrc"),e["sequence"]) in audio_drops and
                    audio_originals.get((e.get("ssrc"),e["sequence"]))==e.get("payload_sha256")
                    for e in red_events)
    browser_video=next(r for r in session["stats"] if r["kind"]=="video" and r["type"]=="inbound-rtp")
    summary=dict(session=session["session"],fec=session["repair"],codec=session["video"],
        rendered_frames=len(rendered),browser_decoded_frames=browser_video["framesDecoded"],
        red_recoveries=len(red_events),red_byte_matches=red_matches if any("payload_sha256" in e for e in red_events) else None,whole_frame_losses=len(lost_frames),lost_frames_really_rendered=len(proven),
        independently_restored_packets=len(restored),restored_bytes_exact=exact,rtx_packets=rtx_packets,
        twcc_feedback_received=len(feedback),twcc_feedback_sent=sum(e["event"]=="twcc.feedback.sent" for e in events),
        actual_encoded_bitrates=sorted(set(encoded)),errors=bad,
        repairs=[e for e in events if e["event"]=="repair.summary"],
        audio=[e for e in events if e["event"]=="audio.decoder.summary"])
    results.append(summary)
    print(json.dumps({k:v for k,v in summary.items() if k not in ("repairs","audio","errors")}),
          "errors",len(bad))
(root/os.getenv("PROOF_FILE","repair-browser-proof.json")).write_text(json.dumps(results,indent=2))
if os.getenv("REQUIRE_PROOF")=="1":
    for result in results:
        assert result["rtx_packets"]==0
        assert result["restored_bytes_exact"]
        assert result["lost_frames_really_rendered"]>0
        assert not result["errors"]
        assert len(result["actual_encoded_bitrates"])>=2
        assert result["twcc_feedback_received"]>0 and result["twcc_feedback_sent"]>0
        assert result["red_recoveries"]>0 and result["red_byte_matches"]==result["red_recoveries"]
if os.getenv("REQUIRE_NORMAL")=="1":
    for result in results:
        assert result["rtx_packets"]>0
        assert not result["errors"]
        scenario=next(s for s in sessions if s["session"]==result["session"])
        assert result["browser_decoded_frames"]>=scenario["seconds"]*25*.9
        if scenario["audio"]=="PCMA":
            assert result["audio"] and result["audio"][-1]["errors"]==0
            assert result["audio"][-1]["fec_frames"]==0 and result["audio"][-1]["plc_samples"]>0
