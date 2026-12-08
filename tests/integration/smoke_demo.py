# 演示环境端到端冒烟：用 WAV 模拟麦克风并连接真实 Studio
# 消费回传轨道、轮询诊断并输出本轮结果，需要已启动的模型服务与演示入口
"""Full ASR/LLM/TTS/WebRTC smoke test for the three Demo entries"""
import argparse,asyncio,json,wave,logging
logging.basicConfig(level=logging.WARNING)
logging.getLogger("aiortc.rtcdtlstransport").setLevel(logging.DEBUG)
from fractions import Fraction
from pathlib import Path
import aiohttp
from aiortc import MediaStreamTrack,RTCPeerConnection,RTCConfiguration,RTCSessionDescription,RTCBundlePolicy
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame
class Input(MediaStreamTrack):
    kind='audio'
    def __init__(self, path):
        super().__init__()
        with wave.open(str(path),'rb') as w:
            self.rate=w.getframerate()
            self.data=w.readframes(w.getnframes())
        self.next_start=self.rate
        self.step=self.rate//50
        self.pts=0
        self.start=None
    def repeat(self):
        self.next_start=self.pts+self.rate
    async def recv(self):
        clock=asyncio.get_running_loop()
        if self.start is None:self.start=clock.time()
        await asyncio.sleep(max(0,self.start+self.pts/self.rate-clock.time()))
        p=(self.pts-self.next_start)*2
        raw=(self.data[p:p+self.step*2] if p>=0 else b'').ljust(self.step*2,b'\0')
        frame=AudioFrame(format='s16',layout='mono',samples=self.step)
        frame.planes[0].update(raw.ljust(frame.planes[0].buffer_size,b'\0'))
        frame.sample_rate=self.rate
        frame.pts=self.pts
        frame.time_base=Fraction(1,self.rate)
        self.pts+=self.step
        return frame
# 创建测试连接、发送夹具音频并等待可观察的对话结果，结束时释放客户端资源
async def main(args):
    pc=RTCPeerConnection(RTCConfiguration(iceServers=[],bundlePolicy=RTCBundlePolicy.MAX_BUNDLE))
    @pc.on('connectionstatechange')
    def state(): print('Client connection',pc.connectionState,flush=True)
    counts={'audio':0,'video':0}
    tasks=[]
    source=Input(args.input)
    sid=None
    # 停止时刷新缓冲尾部，不再等待预取条件
    async def drain(track):
        try:
            while True:
                await track.recv()
                counts[track.kind]+=1
        except MediaStreamError:pass
    @pc.on('track')
    def track(t):tasks.append(asyncio.create_task(drain(t)))
    pc.addTrack(source)
    pc.addTransceiver('video',direction='recvonly')
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as http:
        base={'melo':'http://studio:29400','moss':'http://studio-moss:29411','kokoro':'http://studio-kokoro:29412'}[args.service]
        try:
            await pc.setLocalDescription(await pc.createOffer())
            async with http.post(base+'/api/rtc',json={'type':pc.localDescription.type,'sdp':pc.localDescription.sdp,'auto':True}) as r:
                r.raise_for_status()
                answer=await r.json()
            sid=answer['session']
            await pc.setRemoteDescription(RTCSessionDescription(answer['sdp'],answer['type']))
            previous_turn = None
            segments = []
            for number in range(args.turns):
                if number:
                    await asyncio.sleep(args.gap)
                    source.repeat()
                for _ in range(120 if args.service=="moss" else 60):
                    await asyncio.sleep(1)
                    if _ % 10 == 0: print('Progress',pc.connectionState,counts,'input pts',source.pts,flush=True)
                    async with http.get(base+'/api/sessions/'+sid+'/trace') as r:
                        r.raise_for_status();result=await r.json()
                    if result.get('turn') != previous_turn and not result.get('busy') and result.get('status') in ('complete','failed','cancelled'):
                        break
                assert result.get('turn') != previous_turn and not result.get('busy') and result.get('status') == 'complete', result
                assert result.get('asr_preview'), result
                previous_turn = result['turn']
                segments.extend(event['segment'] for event in result['events']
                                if event['stage'] == 'asr.start' and 'segment' in event)
            if args.turns > 1:
                assert len(segments) == args.turns and all(a < b for a,b in zip(segments, segments[1:])), segments
            result['received_frames']=counts
            result['client_connection']=pc.connectionState
            if args.output:
                args.output.parent.mkdir(parents=True,exist_ok=True)
                args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2))
            print(json.dumps({'status':result.get('status'),'asr':result.get('asr_preview'),'reply':result.get('reply_preview'),'segments':segments,'frames':counts,'failure':[e for e in result.get('events',[]) if e['stage']=='failure']},ensure_ascii=False),flush=True)
            assert result.get('status')=='complete' and counts['audio']>0 and counts['video']>0
        finally:
            if sid:
                async with http.delete(base+'/api/sessions/'+sid) as r:r.raise_for_status();await r.read()
            source.stop()
            await pc.close()
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
if __name__=="__main__":
    parser=argparse.ArgumentParser(description="Demo full-session smoke test on the Compose network")
    parser.add_argument("--service",choices=("melo","moss","kokoro"),default="melo")
    parser.add_argument("--input",type=Path,default=Path(__file__).resolve().parents[1]/"fixtures/smoke-input.wav")
    parser.add_argument("--output",type=Path,help="Optional JSON result file")
    parser.add_argument("--turns",type=int,default=1,help="Replay the fixture on the same WebRTC connection")
    parser.add_argument("--gap",type=float,default=0,help="Extra idle seconds between turns")
    args=parser.parse_args()
    if args.turns < 1:
        parser.error("--turns must be positive")
    asyncio.run(main(args))
