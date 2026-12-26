# Studio SIP 接入与联调

Studio 支持 SBC 分机注册和静态 Trunk，保留 WebRTC 入口。每次 SIP 呼入建立独立对话 Session，支持 PCMA 双向语音和 H.264 数字人视频。

## 本机 Docker 版 7115

[整套启停](#启动重启和停止) · [PowerShell](#powershell) · [SIP 配置](#sip-模式与配置) · [查日志](#实时查看注册和通话日志) · [常见问题](#常见问题) · [目录与依赖](#目录与依赖) · [Docker 回环](#docker-sip-回环) · [FreeSWITCH 联调](#freeswitch-真实模型联调)

**SIP 和 WebRTC 共用 Studio 进程。** 在原项目目录可以单独启动、停止或重启 Studio，无法只重启 SIP。要重新注册分机，请在没有通话时重启 Studio。此操作会断开所有 SIP 和 WebRTC 会话，模型和 GPU 渲染器继续运行。

### 启动、重启和停止

**Windows 一键启动整套项目**　双击 [start-docker-demo.cmd](../bin/windows-docker/start-docker-demo.cmd)。Docker Desktop 未启动时脚本会尝试自动启动，并等待 WSL 中的 Docker 引擎就绪。启动完成后先看服务检查结果，再按[注册日志](#实时查看注册和通话日志)确认分机状态。等待时间和失败处理见 [Windows 启动与状态检查](deployment.md#windows-启动与状态检查)。

**Windows 一键停止**　结束通话后双击 [stop-docker-demo.cmd](../bin/windows-docker/stop-docker-demo.cmd)，Studio 正常退出时会注销分机并释放 TURN 中继。若还要关闭 Docker Desktop，改用 [stop-docker-all.cmd](../bin/windows-docker/stop-docker-all.cmd)，这会中断其他 Docker Desktop 项目。两个入口都会移除项目容器和网络，保留数据卷。仅想暂停并保留容器时使用下方的 `stop` 命令。详见 [Windows 一键启停](deployment.md#windows-一键启停)。

首次使用先检查[目录与依赖](#目录与依赖)。整套启动用 `up`，它会创建缺少的容器，启动模型、渲染器、WebRTC TURN 和 Studio。仅当依赖都已运行且 Studio 容器已存在时，才用 `start studio`。

#### WSL

```bash
cd /home/officepc/workspace/Products/AvaStack-studio

# 从全部停止状态启动整个项目
bash bin/demo up -d --no-build --pull never --wait studio

# 查看服务状态
bash bin/demo ps

# 以下操作按需选一条
bash bin/demo restart studio  # 重读 SIP 配置，注册模式下重新注册
bash bin/demo stop studio     # 仅停止 Studio，正常退出时注销分机
bash bin/demo start studio    # 仅启动已存在的 Studio 容器
bash bin/demo stop            # 停止整套服务并保留容器
bash bin/demo down            # 停止并移除项目容器和网络，保留命名卷
```

#### PowerShell

在任意 PowerShell 目录按需运行。避免多个实例同时注册同一号码或占用 29500 端口。

```powershell
# 启动整套服务，等待模型、GPU 渲染器、WebRTC TURN 和 Studio 健康
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo up -d --no-build --pull never --wait studio

# 查看所有服务状态
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo ps

# 仅重启已运行的 Studio，重新读取 SIP 配置，当前通话会断开
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo restart studio

# 依赖仍在运行时，可以单独停止或启动已有的 Studio 容器
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo stop studio
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo start studio

# 整套停止，Studio 正常退出时自动注销并释放中继，保留容器和数据卷
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo stop

# 停止并移除项目容器和网络，保留命名卷
wsl.exe -d Ubuntu --cd /home/officepc/workspace/Products/AvaStack-studio -- bash bin/demo down
```

[健康检查](http://127.0.0.1:29500/healthz) 返回 `{"ready": true}` 表示 HTTP 服务就绪。拨打 **7115** 前，还要确认本次启动的日志中有四路 TURN 分配和有效期大于 0 的注册成功记录。

### SIP 模式与配置

修改项目根目录的 `.env`，然后执行 `bash bin/demo restart studio`。若同时修改了 Compose 端口映射、挂载或容器环境变量，重新执行整套 `up` 命令以应用变更。

| `STUDIO_SIP_PORT` | `STUDIO_SIP_REGISTER` | 启动行为 |
|---|---|---|
| 未设置或 `0` | 任意 | 关闭 SIP，不导入 PJSUA2，不注册。WebRTC 仍可使用 |
| `1` 到 `65535` | 未设置或 `0` | 静态 Trunk，监听 UDP，按 `STUDIO_SIP_PEER` 限制来源，不注册 |
| `1` 到 `65535` | `1` | 分配 SIP TURN 中继，向 SBC 注册、自动续期，正常关闭时注销 |

**关闭 SIP** 时把 `STUDIO_SIP_PORT` 改为 `0`。只把 `STUDIO_SIP_REGISTER` 改为 `0` 会保留静态监听。

#### 注册分机 7115

本机使用以下配置。分机鉴权和 TURN 凭据保留在本机 `.env`，完整字段见 [.env.example](../.env.example)。进程环境变量优先于文件。

```dotenv
STUDIO_SIP_PORT=15062
STUDIO_SIP_REGISTER=1
STUDIO_SIP_BIND=auto
STUDIO_SIP_USERNAME=7115
STUDIO_SIP_TURN_URLS=turn:5g.vsbc.com:60000?transport=udp
STUDIO_SIP_TURN_REFRESH_SECONDS=15
```

保留 [.env.example](../.env.example) 中的其他 SIP 字段，按实际环境填写以下参数。示例文件中的口令留空。

| 功能 | 配置项 |
|---|---|
| SBC 信令地址与注册域 | `STUDIO_SIP_HOST`、`STUDIO_SIP_SERVER_PORT`、`STUDIO_SIP_DOMAIN` |
| 分机、鉴权账号和密码 | `STUDIO_SIP_USERNAME`、`STUDIO_SIP_AUTH_USERNAME`、`STUDIO_SIP_PASSWORD` |
| 请求的注册有效期（秒） | `STUDIO_SIP_EXPIRES`，最终以 SBC 响应为准 |
| SIP 专用 UDP TURN | `STUDIO_SIP_TURN_URLS`、`STUDIO_SIP_TURN_USERNAME`、`STUDIO_SIP_TURN_CREDENTIAL` |

注册模式下音视频共用一组预分配的四路中继，同一时间接听一路 SIP。WebRTC 的 TURN 配置独立。

#### 静态 Trunk

```dotenv
STUDIO_SIP_PORT=5060
STUDIO_SIP_REGISTER=0
STUDIO_SIP_BIND=auto
STUDIO_SIP_PEER=127.0.0.1
```

回环地址只适用于同一网络命名空间。连接外部中继时填入实际信令源 IPv4，并确保对端可访问 SIP 和媒体 UDP 端口。统一 Demo 默认没有发布这些 UDP 端口。

### 实时查看注册和通话日志

在 WSL 项目根目录运行以下命令，按需选择完整日志或过滤日志。

```bash
bash bin/demo logs -t --tail 100 -f studio
bash bin/demo logs -t --tail 100 -f studio 2>&1 | grep --line-buffered -E 'REGISTER|SIP|TURN|RTP|RTCP'
```

在 PowerShell 中运行。第一条显示完整日志，第二条在 WSL 内过滤，按 `Ctrl+C` 只结束跟踪。去掉 `-f` 可单次查看最近的记录。时间戳末尾的 `Z` 表示 UTC。

```powershell
wsl.exe -d Ubuntu --cd / -- docker logs -t --tail 100 -f xavatar-unified-studio-1

wsl.exe -d Ubuntu --cd / --exec sh -c 'docker logs -t --tail 100 -f xavatar-unified-studio-1 2>&1 | grep --line-buffered -e REGISTER -e SIP -e TURN -e RTP -e RTCP'
```

| 日志关键字 | 含义 |
|---|---|
| `REGISTER 200 OK，有效期 60 秒` | 注册或续期成功。有效期由 SBC 决定 |
| `REGISTER 200 OK，有效期 0 秒` | 注销成功 |
| `TURN audio RTP`、`TURN audio RTCP`、`TURN video RTP`、`TURN video RTCP` | 四路中继已分配，端口可能随启动变化 |
| `TURN refresh ... TTL=600` | 中继刷新成功，剩余有效期为 600 秒。正常刷新仅在 DEBUG 级别输出，刷新失败仍记录错误 |
| `收到 INVITE 来电`、`信令来源` | 主叫、被叫和实际信令来源。按 Call-ID 追踪同一通电话，创建会话后还有 session 标识 |
| `接受来电 INVITE 200 OK` | 已应答，记录音视频编码、TURN 或直连。此时还要等待 ACK |
| `拒接 INVITE`、`应答失败` | 查看拒接原因、状态码或发送异常 |
| `通话已接通 CONFIRMED` | 对端已确认接通 |
| `通话结束 DISCONNECTED` | 查看状态码、原因和接通时长。有明确事件时区分对端 BYE、对端 CANCEL、本端挂断和拒接 |
| `SIP 媒体资源已释放` | 本通话的媒体流已关闭，注册模式下中继可供下次来电复用 |
| `中继 ... 对端`、`收到对端首包` | 已绑定媒体对端、对应通道开始收包 |
| `结束，提交 ... 包，发送错误 ... 次，收到 ... 包` | 本次媒体流结束，按通道统计收发情况 |
| `TURN allocation deleted` | 中继分配已释放 |

例如，7115 实测中音频 RTP 提交 2552 包、收到 2547 包，视频 RTP 提交 16368 包，发送错误均为 0。数字人视频为单向下行，视频 RTP 收到 0 包符合该模式。挂断方向以信令日志为准，媒体发送统计不能证明远端已播放。

### 常见问题

| 现象 | 优先检查 |
|---|---|
| 页面可用，没有 REGISTER | 核对端口、注册开关和本次启动日志。确认运行的是统一 Demo 的 `studio` 服务 |
| Studio 启动失败 | 执行 `bash bin/demo logs --tail 100 studio`，检查 PJSUA2、缺失配置和 TURN 分配错误 |
| 已注册但无法接听 | 按 Call-ID 查看 INVITE。403 检查信令来源，486 检查线路与会话容量，488 检查音频协商，503 检查接听状态与媒体资源 |
| 使用旧的容器名查不到日志 | 在当前仓库执行 `bash bin/demo ps`，再按服务名查看 `studio` 日志 |

#### PowerShell 中文乱码

优先使用上面的 WSL 内过滤命令，避免中文先经过 PowerShell 的 `Select-String` 管道。如果仍有乱码，在当前 PowerShell 窗口执行以下命令再查看日志，无需重启 Studio。

```powershell
chcp 65001
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
```

### 目录与依赖

当前项目目录在 Windows 映射为 `F:\home\officepc\workspace\Products\AvaStack-studio`，在 Ubuntu 中为 `/home/officepc/workspace/Products/AvaStack-studio`。未映射 F 盘时，可在资源管理器打开 `\\wsl.localhost\Ubuntu\home\officepc\workspace\Products\AvaStack-studio`。

| 项目相对路径或 Docker 卷 | 容器内路径 | 用途 |
|---|---|---|
| `.env` | `/repo/.env` | 本机 SIP 注册和 TURN 凭据 |
| `services/studio/` | `/repo/services/studio/` | Studio 源码，含 [SIP 信令](../services/studio/sip/signaling.py) 和 [媒体与 TURN](../services/studio/sip/media.py) |
| `.local/pjsip/linux/` | `/pj/` | Linux Python 3.12 的 PJSUA2 绑定 |
| Docker 命名卷 `xavatar-unified_demo-data` | `/data/` | 统一 Demo 运行数据 |

统一 Demo 需要 Docker Desktop 的 Ubuntu WSL 集成、已准备的[模型与镜像](deployment.md#首次准备统一-demo)。启用 SIP 时还需 Linux Python 3.12 的 PJSUA2 绑定，本机使用 `pjsua2-python==2.15.1.post1`。

## Docker SIP 回环

配置实时渲染后，支持 PCMA 双向语音和 H.264 单向数字人视频。视频要求对端提供 RTP/AVP、H.264 基线档次、级别至少 3.1、packetization-mode=1，且视频目的地址等于 STUDIO_SIP_PEER。音视频均由 [SipMedia](../services/studio/sip/media.py) 通过 aiortc 收发。音频使用 PCMA 接收重排与丢包补偿，视频复用分片节奏控制。每路媒体各有一对 RTP/RTCP 端口，目的地址必须匹配配置的对端 IPv4。PJSUA2 使用第三方媒体模式，不创建真实媒体套接字。未提供兼容视频时保留语音。

运行 [本机回环](../tests/integration/smoke_sip.py) 无需启动 Demo 或模型。脚本用临时端口发起 INVITE，输入 400 Hz 音频，经过真实 Session 和模拟识别、对话及合成服务，验证收到 800 Hz 的 PCMA 回复、BYE 成功和会话回收。

在 WSL 项目根目录执行。测试容器仅使用回环网络，不读取注册账号。

```bash
docker run --rm --network none -w /repo/services \
  -v "$PWD/services:/repo/services:ro" -v "$PWD/tests:/repo/tests:ro" \
  -v "$PWD/.local/pjsip/linux:/pj:ro" -e PYTHONPATH=/pj:/repo/services:/opt/studio-dependencies \
  --entrypoint python xavatar-studio/studio:unified -B -u /repo/tests/integration/smoke_sip.py
```

## 本机 SRTP 联调

默认沿用 RTP/AVP。设置 `STUDIO_SIP_SRTP=1` 后，音视频仅接受 RTP/SAVP，使用 SDES 的 AES_CM_128_HMAC_SHA1_80，每个媒体方向独立生成密钥。缺少有效音频密钥时拒绝呼叫，不兼容的视频行不启用。aiortc 负责收发和编解码，UDP 适配端通过 pylibsrtp 保护 RTP 和 RTCP。

当前仅供回环试验，监听和对端均须为 IPv4 回环地址。SIP UDP 中的 SDP 携带明文密钥，勿保存或分享含密钥的信令和抓包。跨机使用前需另行保护信令及中继各段。此模式与 WebRTC 的 DTLS-SRTP 协商不同。

沿用以下 FreeSWITCH 测试容器与渲染配置，脚本使用 `--trunk --video --srtp`，测试端会为临时 Studio 启用 SRTP。主叫对语音和 H.264 执行认证解密，并检查 SRTCP 报告。

## FreeSWITCH 真实模型联调

先启动统一 Docker Demo。在 WSL 项目根目录运行以下命令。测试端与 FreeSWITCH 共用网络命名空间，SIP 和 RTP 在回环地址上交换，模型请求通过 Docker 服务名访问。使用本地 freeswitch-lab 镜像和[独立拨号规则](../tests/integration/sip_trunk.xml)。

```bash
docker run --rm -d --name xavatar-fs-trunk-check --network xavatar-unified_default \
  -v "$PWD/tests/integration/sip_trunk.xml:/usr/local/freeswitch/etc/freeswitch/freeswitch.xml:ro" freeswitch-dev:1.11.2
net=container:xavatar-fs-trunk-check
# 等待 Sofia 启动后拨打 8001
docker run --rm --network "$net" -w /repo/services -v "$PWD/services:/repo/services:ro" -v "$PWD/tests:/repo/tests:ro" \
  -v "$PWD/.local/pjsip/linux:/pj:ro" -e PYTHONPATH=/pj:/repo/services:/opt/studio-dependencies \
  --entrypoint python xavatar-studio/studio:unified -B -u /repo/tests/integration/smoke_sip.py --trunk
docker stop xavatar-fs-trunk-check
```

主叫向 15060 发送 INVITE，FreeSWITCH 转接至 15062。当前测试配置开启 bypass media，端点在同一回环网络直传 RTP。跨机时需单独规划媒体地址白名单。测试播放 smoke-input.wav，检查真实识别、模型回答、合成回传和 BYE 清理。

视频联调使用运行中的 Wav2Lip。在上述 Studio 容器命令的镜像名前增加 `-e STUDIO_DIRECT_RENDER_URL=ws://wav2lip:29521/stream`（替换为实际可达地址），脚本参数改为 `--trunk --video`。统一 aiortc 后的本机复测解码 274 帧 720×1280 视频，主叫收到 1036 个 PCMA 包，其中 52 个达到有声阈值。初测首个有声配对的服务端轨道读取时差为 513 ms，使用 veryfast 编码预设后单次复测约 132 ms，未测接收端口型同步。尚未验证 FreeSWITCH 转发音视频、跨机或多路并发。

## 分阶段验收

下表列出研发阶段的验收目标。当前注册模式只支持单路来电，外呼和同一分机多路并发仍属于规划范围。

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
