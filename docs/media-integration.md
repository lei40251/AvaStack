# 完整媒体联调记录（2026-12-06）

本次使用真实固定录音与 WebRTC 收发，核对当前文档中的请求、响应和顺序。没有重建、重启或修改现有服务配置；新建测试会话均已关闭。

## 1. 测试方式与范围

| 验证方式 | 实际服务与配置 | 结果 |
| --- | --- | --- |
| 现有正式入口 | http://127.0.0.1:29401；FunASR→本地Qwen 0.5B→MeloTTS；自动分句、Opus FEC开启，服务端抓包关闭 | 1轮complete；收到回复音视频，线路观察到上行106、下行101个带LBRR的Opus包 |
| 一次性当前源码Studio实例 | 复用现有真实模型服务，记录Providers实际发出的WS/HTTP参数和消费的响应；仅测试实例开启诊断 | 下表3个场景均complete，真实媒体收发及诊断导出通过 |
| 正式入口API探测 | 静音WebRTC测试会话，不触发模型推理；检查静态页、Origin、OPTIONS、HEAD及无轮次/无文件状态 | 15次请求符合文档，测试会话关闭后无文件路径符合404约定 |

正式运行镜像中的 __main__.py、session.py、providers.py、media.py、diagnostics.py、config.py 与工作区源码哈希一致。一次性实例直接加载当前源码；测试环境不同，因此下列耗时/帧数不作为不同引擎的公平性能对比。

| 场景 | 模式 | TTS请求次数 / PCM总字节 | 客户端收到音频帧 / 视频帧 | 关键顺序 |
| --- | --- | --- | --- | --- |
| MeloTTS | 自动分轮、分句 | 2 / 102100 | 396 / 200 | 先准备内置视频，再LLM；首回复音频帧早于LLM结束 |
| MOSS | 手动start/stop、整段 | 1 / 116424 | 554 / 279 | LLM完成→内置视频准备→TTS；手动结束输入再取终稿 |
| Kokoro | 自动分轮、整段 | 1 / 176400 | 844 / 424 | LLM完成→内置视频准备→TTS；首视频帧早于首音频帧 |

帧数包括会话期间的静音/占位视频，不等于回复有效帧数；另检查收到非零音频样本。非零样本不能证明语音可懂度或扬声器实际出声，本次不测耳端延迟。

## 2. 实际模型请求与响应核对

### FunASR WS

- 开始配置实际包含 mode=2pass、wav_name=本轮turn、is_speaking=true、wav_format=pcm、audio_fs=16000、chunk_size=[5,10,5]、chunk_interval=10、itn=false
- 之后发送PCM二进制块；队列结束后先发余量，再发 {"is_speaking":false,"is_end":true}
- 实际在线消息为 mode=2pass-online、is_final=false；最后收到2pass-offline、is_final=true的终稿
- 本次返回键为 is_final/mode/text/wav_name；没有返回is_end/timestamp/stamp_sents，印证这些字段不应设为每条必有
- 按记录时间核对：本地结束消息→最终响应→LLM请求；提交给LLM的user.content等于离线段拼接文本

同一夹具，自动场景识别为“欢迎使用数字人语音助手。”，手动场景为“你好，欢迎使用数字人语音助手。”。这说明录音模式/输入时序下识别结果可能不同；本次未定位识别差异原因，也不把预录回填视为准确率保证。

### LLM SSE

实际JSON为指定本地模型、stream=true、max_tokens=120，messages仅含固定system提示和本轮ASR终稿。响应为text/event-stream，逐事件choices[0].delta.content，并以data: [DONE]结束。没有在SSE返回完整message对象或usage；文档中的“仅解析首个choice增量、不自动带历史”与记录一致。本地服务仍按自身上限生成，不因收到120就承诺输出120 token。

### TTS表单与PCM

实际请求字段均为tts_text/spk_id，spk_id=ZH；请求文本满足1–240字符限制。三种服务都返回200 application/octet-stream，Content-Length与接收完整字节数一致，非空且偶数字节；健康接口均报告sample_rate=22050。

Melo分句实际依次提交“你好！”与“有什么我可以帮助你的吗？”，分别18644与83456字节；MOSS/Kokoro则各提交一次完整回复。按记录确认同轮TTS请求串行，合成文本拼接与LLM回复一致，trace中的tts.end.bytes等于所有PCM响应之和。

## 3. 实际会话API核对

- rtc返回的session被原样用于后续路径；start创建独立turn，手动场景重复start返回409
- 无轮次trace只含auto/busy/capture_ended/saved_turn；进入轮次后增加快照与预览
- stop未建轮次时409，正文“当前没有录音”；手动stop成功响应processing，不代表回复已生成
- 等saved_turn等于目标turn且busy=false后，turns列表和单轮下载可用；下载JSON不含预览或会话附加字段
- 活动会话capture.available=false，下载ZIP为409；关闭后trace为404“会话已结束”
- 测试实例诊断开启时，关闭后capture.available=true，ZIP包含轮次JSON及RTC白名单文件；manifest无写入错误、无截断、无丢记录
- 正式入口抓包关闭且未产生任何轮次时，关闭后capture四项均false，turns=[]，capture.zip为404“该会话暂无已保存的诊断文件”
- 正式入口允许匹配的Origin，拒绝其他Origin（403“Origin 不匹配”）；OPTIONS返回405，HEAD /healthz返回200且无Body

这些响应与 [外部API说明](external-api.md) 和 [诊断字典](trace-schema.md) 一致。

## 4. 本次明确的说明边界

1. audio_first_frame与video_first_frame没有固定先后；Kokoro场景中视频先约3.16ms，等待完成应判断实际事件而不是固定排序
2. 自动VAD前置回填用于减轻漏句首风险，不承诺不同模式产生相同ASR文本
3. 分句的“可以重叠”是执行能力，本次Melo观察到；整段分支不能引用这个结果声称LLM未结束就开播
4. 本次未启用Renderer（RENDER_URL为空，也没有运行中的渲染服务）、云端LLM、公网TURN/HTTPS认证或模拟丢包，因此不把这些条件路径写成已经实测通过
5. 本次客户端为aiortc录音回放；没有验证真实浏览器/设备扬声器播放或所有浏览器编解码组合

原始观察脚本、逐条交互、会话文件和报告保存于本机 .local/media-audit/，不纳入源码交付；总报告为 full-media-verification.json。网络不可达的测试入口已改为Compose DNS，观察脚本已改用帧字节检查以避免额外NumPy依赖；这两项属于测试环境调整，不是生产服务接口缺陷。

## 5. 后续弱网专项验证

后续已单独完成真实Chrome视频下行20%丢包的NACK/RTX验证，并分析用户提供会话中的RED/Opus FEC/PLC证据，见 [音频弱网恢复与抓包识别](audio-resilience.md)。第4节的未覆盖项描述本页原始完整链路测试范围，不包括这次后续专项验证。
