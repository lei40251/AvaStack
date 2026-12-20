# SIP 独立通话接入计划

目标是让同一个服务号码接听多路相互独立的数字人通话，保留 WebRTC 入口。每次 SIP 呼入建立一个自动对话 Session，使用 FunASR 长连接持续识别、分轮和打断。当前已接入 PJSIP UDP 呼入和 aiortc PCMA 双向语音，默认关闭。已验证本机直呼和 FreeSWITCH 实验环境静态中继。

## Windows 本机接入

在项目根目录使用 Windows x64 和 Demo 的 Python 3.12。当前机器已将第三方 PJSUA2 绑定放在 `.local/pjsip/win`，新环境才需要安装。安装时使用带 pip 的 Python 3.12 执行以下命令。

```powershell
py -3.12 -m pip install --only-binary=:all: --no-deps --require-hashes -r services/studio/requirements/sip-win.txt --target .local/pjsip/win
```

启动 Demo 前设置以下环境变量。端口为 0 或未设置时不开启 SIP，不导入绑定。

```powershell
$env:STUDIO_SIP_PORT = '5060'
$env:STUDIO_SIP_BIND = '127.0.0.1'
$env:STUDIO_SIP_PEER = '127.0.0.1'
.\bin\start-demo.ps1
```

本机软电话可拨 `sip:8001@127.0.0.1:5060`，使用 UDP 和 PCMA/8000。8001 是示例被叫号，当前按来源 IPv4 准入，不区分被叫号码。对接静态中继时把 BIND 设为主机实际内网地址，PEER 设为 FreeSWITCH 的信令源地址，由 FreeSWITCH 将目标号码路由到该地址和端口。仅用于受控内网，需限制防火墙来源并保证 SDP 协商的 RTP/RTCP 端口可达。当前无加密和账号认证，禁止直接暴露到公网。

配置实时渲染后，支持 PCMA 双向语音和 H.264 单向数字人视频。视频要求对端提供 RTP/AVP、H.264 基线档次、级别至少 3.1、packetization-mode=1，且视频目的地址等于 STUDIO_SIP_PEER。音视频均由 [SipMedia](../services/studio/sip/media.py) 通过 aiortc 收发。音频使用 PCMA 接收重排与丢包补偿，视频复用分片节奏控制。每路媒体各有一对 RTP/RTCP 端口，目的地址必须匹配配置的对端 IPv4。PJSUA2 使用第三方媒体模式，不创建真实媒体套接字。未提供兼容视频时保留语音。

运行 [本机回环](../tests/integration/smoke_sip.py) 无需启动 Demo 或模型。脚本用临时端口发起 INVITE，输入 400 Hz 音频，经过真实 Session 和模拟识别、对话及合成服务，验证收到 800 Hz 的 PCMA 回复、BYE 成功和会话回收。

```powershell
$env:PYTHONPATH = 'services;.local/pjsip/win'
& '.\.local\windows-demo-venv\Scripts\python.exe' -B tests/integration/smoke_sip.py
```

## 本机 SRTP 联调

默认沿用 RTP/AVP。设置 `STUDIO_SIP_SRTP=1` 后，音视频仅接受 RTP/SAVP，使用 SDES 的 AES_CM_128_HMAC_SHA1_80，每个媒体方向独立生成密钥。缺少有效音频密钥时拒绝呼叫，不兼容的视频行不启用。aiortc 负责收发和编解码，UDP 适配端通过 pylibsrtp 保护 RTP 和 RTCP。

当前仅供回环试验，监听和对端均须为 IPv4 回环地址。SIP UDP 中的 SDP 携带明文密钥，勿保存或分享含密钥的信令和抓包。跨机使用前需另行保护信令及中继各段。此模式与 WebRTC 的 DTLS-SRTP 协商不同。

沿用以下 FreeSWITCH 测试容器与渲染配置，脚本使用 `--trunk --video --srtp`，测试端会为临时 Studio 启用 SRTP。主叫对语音和 H.264 执行认证解密，并检查 SRTCP 报告。

## FreeSWITCH 真实模型联调

在 WSL 项目根目录运行。使用 freeswitch-lab 的本地镜像和[独立拨号规则](../tests/integration/sip_trunk.xml)，仅在 Demo 模型转发容器的回环网络内测试。需要本机 FunASR、MeloTTS、Qwen 在 29605–29607 可用。Linux x86_64 绑定使用 Python 3.12 的 pjsua2-python 2.15.1.post1 wheel，解压至 `.local/pjsip/linux`，保留随附的动态库目录。

```bash
net=container:xavatar-studio-demo-demo-tts-relay-1
docker run --rm -d --name xavatar-fs-trunk-check --network "$net" \
  -v "$PWD/tests/integration/sip_trunk.xml:/usr/local/freeswitch/etc/freeswitch/freeswitch.xml:ro" freeswitch-dev:1.11.2
# 等待 Sofia 启动后拨打 8001
docker run --rm --network "$net" -v "$PWD/services:/repo/services:ro" -v "$PWD/tests:/repo/tests:ro" \
  -v "$PWD/.local/pjsip/linux:/pj:ro" -e PYTHONPATH=/pj:/repo/services:/opt/studio-dependencies \
  --entrypoint python xavatar-studio/studio:0.1.2-demo -B -u /repo/tests/integration/smoke_sip.py --trunk
docker stop xavatar-fs-trunk-check
```

主叫向 15060 发送 INVITE，FreeSWITCH 转接至 15062。当前测试配置开启 bypass media，端点在同一回环网络直传 RTP。跨机时需单独规划媒体地址白名单。测试播放 smoke-input.wav，检查真实识别、模型回答、合成回传和 BYE 清理。

视频联调使用运行中的 Wav2Lip。在上述 Studio 容器命令的镜像名前增加 `-e STUDIO_DIRECT_RENDER_URL=ws://host.docker.internal:29523/stream`（替换为实际可达地址），脚本参数改为 `--trunk --video`。统一 aiortc 后的本机复测解码 274 帧 720×1280 视频，主叫收到 1036 个 PCMA 包，其中 52 个达到有声阈值。初测首个有声配对的服务端轨道读取时差为 513 ms，使用 veryfast 编码预设后单次复测约 132 ms，未测接收端口型同步。尚未验证 FreeSWITCH 转发音视频、跨机或多路并发。

## 分阶段验收

| 阶段 | 改动范围 | 验收条件 |
| --- | --- | --- |
| 1 会话解耦 | [会话管理](../services/studio/session/session_manager.py)、[连接接口](../services/studio/media/connection.py)、[WebRTC 适配](../services/studio/rtc/connection.py) 和纯音频对话 | 两路状态互不影响，拒绝超限请求，协商失败、挂断、过期及进程退出均回收。纯语音跳过视频渲染，原直驱与音视频对话可用 |
| 2 SIP 语音 | 建立可选的 PJSIP 信令和 aiortc 媒体入口。先通过本机直呼和静态中继跑通一路 PCMA，再支持分机注册、保活与外呼 | 双向语音可懂，自动分轮、打断、CANCEL、BYE、超时及重拨通过。未授权来源被拒绝，默认关闭 SIP |
| 3 SIP 视频 | H.264 协商、数字人画面注入、音画同步、关键帧请求及丢包恢复 | 和目标 SIP 客户端互通，纯音频仍可接听。对 SIP 明文 RTP 单独做弱网测试，记录实际协商的反馈能力 |
| 4 多路独立通话 | 同一号码多路来电，按通话隔离音频、视频和轮次。对模型服务做限流、排队和取消 | 两路同时说话不串音，挂断一路不影响另一路。容量不足时明确拒接，模型任务可回收 |
| 5 容量与长稳 | 从 2 路开始逐级增加并发，记录首音、视频帧率、音画偏差、丢包、内存与推理耗时 | 按目标机器实测设置接入上限和资源余量，反复呼入、挂断后资源恢复 |

## 第一阶段接入约定

- 同一个 Studio 应用共用一个 SessionManager。连接工厂只在有剩余名额时执行。所有创建与释放都在应用事件循环中调用，未来 PJSIP 工作线程需将事件安全交回该循环。
- 一路通话对应一个 Session。音频输入经 attach 和 recv 交给会话重采样。纯音频使用 video=False，只消费回复音频。WebRTC 的 ICE、抓包及统计留在适配层。
- 当前 STUDIO_MAX_SESSIONS 默认 4，约束单进程活动、协商及清理中的会话总数。WebRTC 租期保持一小时。额度不代表模型能实时服务的并发数。
- PJSIP 只负责呼叫和 SDP 协商。SIP 使用普通 UDP 传输，不自动获得 WebRTC 的 ICE、DTLS、SRTP 或 TWCC。测试中继先限制在受控网络，不把 SIP 接口直接暴露到公网。

回归入口见[测试说明](testing.md)。[会话测试](../tests/unit/test_session_manager.py)使用真实的本机 WebRTC 和替代模型，验证会话及媒体边界。SIP 呼叫通过上面的独立脚本验收。
