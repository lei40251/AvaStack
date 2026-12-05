# 模型资源准备脚本，执行本文件会访问模型仓库并下载资源
# 先记录仓库修订和文件校验信息，再以四个工作线程下载；断点文件校验通过后才替换正式文件
import concurrent.futures, hashlib, json, subprocess, urllib.request, urllib.parse
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'.local/setup'
OUT.mkdir(parents=True,exist_ok=True)
PROXY='http://127.0.0.1:4781'
op=urllib.request.build_opener(urllib.request.ProxyHandler({'https':PROXY,'http':PROXY}))
# 通过本脚本配置的代理读取仓库元数据，并将响应解析为 JSON
def get(url):
    with op.open(url,timeout=45) as r: return json.load(r)
tasks=[]
# Hugging Face 资源按仓库修订锁定，keep 非空时只保留指定文件
hf=[
('Qwen/Qwen2.5-0.5B-Instruct','qwen',None),
('hexgrad/Kokoro-82M-v1.1-zh','kokoro',{'config.json','kokoro-v1_1-zh.pth','voices/zf_001.pt','README.md','LICENSE'}),
('OpenMOSS-Team/MOSS-TTS-Nano-100M-ONNX','mosstts/MOSS-TTS-Nano-100M-ONNX',None),
('OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX','mosstts/MOSS-Audio-Tokenizer-Nano-ONNX',None),
('csukuangfj/vits-melo-tts-zh_en','vits-melo-tts-zh_en',None)]
for repo,folder,keep in hf:
    d=get('https://huggingface.co/api/models/'+repo+'?blobs=true')
    for s in d['siblings']:
        f=s['rfilename']
        if f=='.gitattributes' or f=='model.int8.onnx' or (keep is not None and f not in keep):continue
        tasks.append(dict(repo=repo,revision=d['sha'],file=f,path=str(ROOT/'models'/folder/f),size=s['size'],expected_sha256=s.get('lfs',{}).get('sha256'),blob=s.get('blobId'),url='https://huggingface.co/'+repo+'/resolve/'+d['sha']+'/'+f))
# FunASR 从 ModelScope 收集各模型文件，并保留远端 SHA-256 用于落盘校验
ms=[
('damo/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-onnx','asr'),
('damo/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online-onnx','online'),
('damo/speech_fsmn_vad_zh-cn-16k-common-onnx','vad'),
('damo/punc_ct-transformer_zh-cn-common-vad_realtime-vocab272727-onnx','punc')]
for repo,folder in ms:
    d=get('https://modelscope.cn/api/v1/models/'+repo+'/repo/files?Revision=master&Recursive=true')
    for s in d['Data']['Files']:
        if s['Type']!='blob' or s['Path']=='.gitattributes':continue
        tasks.append(dict(repo=repo,revision=s['Revision'],file=s['Path'],path=str(ROOT/'models/funasr'/folder/s['Path']),size=s['Size'],expected_sha256=s['Sha256'],url='https://modelscope.cn/api/v1/models/'+repo+'/repo?'+urllib.parse.urlencode({'Revision':s['Revision'],'FilePath':s['Path']})))
manifest=OUT/'model-manifest.json'
manifest.write_text(json.dumps(tasks,indent=2))
print('Download files:',len(tasks),'Total GB:',round(sum(t['size'] for t in tasks)/1e9,2),flush=True)
# 先核对文件长度，再流式计算 SHA-256 与 Git blob SHA-1 验证内容完整性
def verify(p,t):
    if not p.exists() or p.stat().st_size!=t['size']: return False
    sha=hashlib.sha256()
    git=hashlib.sha1(('blob '+str(t['size'])+'\0').encode())
    with p.open('rb') as f:
        while chunk:=f.read(4*1024*1024): sha.update(chunk);git.update(chunk)
    if t.get('expected_sha256') and sha.hexdigest()!=t['expected_sha256']:return False
    if not t.get('expected_sha256') and t.get('blob') and git.hexdigest()!=t['blob']:return False
    t['sha256']=sha.hexdigest()
    return True
# 优先复用已校验文件，否则断点续传到 .part，验证通过后替换正式路径
def download(t):
    p=Path(t['path']);p.parent.mkdir(parents=True,exist_ok=True)
    if verify(p,t):return 'Cached '+str(p.relative_to(ROOT))
    part=p.with_name(p.name+'.part')
    r=subprocess.run(['curl','-x',PROXY,'-fLsS','--retry','4','--retry-all-errors','--connect-timeout','15','--max-time','1800','-C','-','-o',str(part),t['url']],capture_output=True,text=True)
    if r.returncode or not verify(part,t):raise RuntimeError(t['repo']+'/'+t['file']+': '+r.stderr[:250]+' verification failed')
    part.replace(p)
    return 'Verified '+str(p.relative_to(ROOT))
failures=[]
# 并发完成后重新写清单，成功文件附带本次计算的 SHA-256
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    futures={pool.submit(download,t):t for t in tasks}
    for future in concurrent.futures.as_completed(futures):
        try:print(future.result(),flush=True)
        except Exception as e: failures.append(str(e));print('ERROR',str(e),flush=True)
manifest.write_text(json.dumps(tasks,indent=2))
print('DONE errors:',failures,flush=True)
if failures:raise SystemExit(1)
