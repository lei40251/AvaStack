# 会话级明文 RTP/RTCP 抓包与信令诊断，按需启用
# 事件循环只向有界队列投递记录，后台线程写 PCAPNG/JSONL/SDP；关闭时等待后台保存
"""可选的明文 WebRTC 抓包，配合项目锁定的 aiortc 传输接口使用

功能：可选的明文 RTP/RTCP 抓包与信令诊断（写 PCAPNG/JSONL/SDP）。
上游：rtc/connection.py。
下游：Python 标准库。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import hashlib  # 标准库 hashlib：哈希摘要
import json  # 标准库 json：JSON 解析与序列化
import logging  # 标准库 logging：日志记录
import queue  # 标准库 queue：线程安全队列
import socket  # 标准库 socket：网络套接字
import struct  # 标准库 struct：二进制打包/解包
import threading  # 标准库 threading：线程
import time  # 标准库 time：时间函数
from importlib.metadata import version  # 标准库 importlib.metadata：查询已装包版本

LOG = logging.getLogger(__name__)
# 最大抓包文件大小128MiB；STOP 是唯一对象哨兵，通过 is 判断，不会与普通记录混淆
LIMIT = 128 * 1024 * 1024
STOP = object()


# 构造带长度前后缀并按四字节对齐的 PCAPNG 数据块
def block(kind, data):
    # 取负长度对4取模得到 PCAPNG 应追加的字节数；块头包含类型和长度，末尾重复长度供阅读器验证
    data += b"\0" * (-len(data) % 4)
    size = len(data) + 12
    return struct.pack("<II", kind, size) + data + struct.pack("<I", size)


# 编码 PCAPNG 选项的标识、长度与对齐填充
def option(kind, data):
    # 选项采用小端16位类型和数据长度，后面补齐四字节边界
    return struct.pack("<HH", kind, len(data)) + data + b"\0" * (-len(data) % 4)


# 用合成的文档地址和端口封装 IPv4/UDP 报文，抓包不代表真实链路地址
def datagram(data, outbound, ports):
    # 使用 RFC 文档用 IP 地址标识方向，便于 Wireshark 阅读且无需暴露实际网络地址
    source, target = ("192.0.2.1", "192.0.2.2") if outbound else ("192.0.2.2", "192.0.2.1")
    source_port, target_port = ports if outbound else ports[::-1]
    # !HHHH 按大端构造 UDP 头的源/目标端口、长度与校验和
    udp = struct.pack("!HHHH", source_port, target_port, len(data) + 8, 0) + data
    # 构造20字节IPv4基本头；17是UDP协议号，随后计算16位IPv4头部校验和
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, len(udp) + 20, 0, 0, 64, 17, 0,
                         socket.inet_aton(source), socket.inet_aton(target))
    # 将所有16位网络序字段求和、折叠高位进位，取反生成头部校验和
    checksum = sum(struct.unpack("!10H", header))
    while checksum >> 16:
        checksum = (checksum & 65535) + (checksum >> 16)
    return header[:10] + struct.pack("!H", checksum ^ 65535) + header[12:] + udp


# 管理单会话抓包队列、后台写入线程、事件监听及方法恢复
class RtcDiagnostics:
    # 每条连接创建 rtc 子目录与独立后台线程；抓取的是 SRTP 加密前/认证解密后的媒体诊断
    def __init__(self, directory, session):
        self.directory = directory / session / "rtc"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.session = session
        self.started = time.monotonic_ns()
        # queue.Queue 是线程安全的同步队列（不同于 asyncio.Queue），容量4096限制后台写盘积压
        self.items = queue.Queue(maxsize=4096)
        self.dropped = 0
        self.truncated = False
        self.error = None
        self.closed = False
        # 记录每个底层传输的 ID、已替换的方法及事件监听器，关闭时统一恢复
        self.transports = {}
        self.restores = []
        self.listeners = []
        # manifest 保存版本、合成地址、抓包点及传输描述，供离线诊断关联文件
        self.manifest = {
            "session": session, "aiortc": version("aiortc"), "started_utc_ns": time.time_ns(),
            "synthetic": True, "server": "192.0.2.1", "browser": "192.0.2.2",
            "byte_limit": LIMIT, "transports": [],
            "capture_points": {"tx": "before SRTP protection, send attempt",
                               "rx": "after SRTP authentication/decryption, before parsing"},
        }
        # daemon 线程专门串行写文件，事件循环只负责非阻塞投递
        self.thread = threading.Thread(target=self._write, name="rtc-capture-" + session[:8], daemon=True)
        self.thread.start()
        self.event("capture.started")

    # 为后台诊断记录生成时间戳
    def _stamp(self):
        # 同时记录 UTC 绝对纳秒和从会话起点算出的单调纳秒时间
        return {"utc_ns": time.time_ns(), "elapsed_ns": time.monotonic_ns() - self.started,
                "session": self.session}

    # 非阻塞投递写入队列，队列满时按诊断限制处理，避免阻塞媒体链路
    def _enqueue(self, item):
        # 关闭、写入错误或达到大小上限后不再入队；队列满只增加诊断丢弃计数
        if self.closed or self.error or self.truncated:
            return
        try:
            self.items.put_nowait(item)
        except queue.Full:
            self.dropped += 1

    # 将带会话时间戳的结构化事件投递到后台日志队列
    def event(self, name, **fields):
        # ** 解包时间戳和附加字段合并为结构化 JSON 行
        self._enqueue(("event", {**self._stamp(), "event": name, **fields}))

    # 保存指定阶段的 SDP，供会话结束后检查协商结果
    def sdp(self, name, text):
        self._enqueue(("sdp", name, text))
        # 记录 SDP 内容摘要用于匹配具体协商版本
        self.event("sdp.saved", file=name + ".sdp",
                   sha256=hashlib.sha256(text.encode()).hexdigest())

    # 投递明文媒体包及方向信息，交给后台线程落盘
    def packet(self, transport, direction, data):
        from aiortc.rtp import is_rtcp  # 第三方 aiortc：WebRTC 协议实现

        # 将可变媒体数据复制成 bytes，防止底层缓冲复用后后台收到错误内容
        self._enqueue(("packet", self._stamp(), transport, direction,
                       "rtcp" if is_rtcp(data) else "rtp", bytes(data)))

    # 登记需要恢复的事件监听关系，便于关闭时统一清理
    def listen(self, emitter, name, callback):
        emitter.on(name, callback)
        self.listeners.append((emitter, name, callback))

    # 观察连接或传输状态变化并记录事件
    def watch(self, pc):
        for name, attribute in (
            ("signalingstatechange", "signalingState"),
            ("icegatheringstatechange", "iceGatheringState"),
            ("iceconnectionstatechange", "iceConnectionState"),
            ("connectionstatechange", "connectionState"),
        ):
            # lambda 默认参数捕获当前循环的 name、attribute，避免所有回调最后都引用同一个变量
            self.listen(pc, name, lambda name=name, attribute=attribute:
                        self.event(name, state=getattr(pc, attribute)))

    # 绑定连接的事件与传输诊断钩子
    def attach(self, pc):
        # 应用依赖 aiortc 私有传输方法，因此需匹配固定版本
        if self.manifest["aiortc"] != "1.15.0":
            raise RuntimeError("RTC diagnostics requires aiortc==1.15.0")
        for transceiver in pc.getTransceivers():
            for transport in (transceiver.sender.transport, transceiver.receiver.transport):
                # BUNDLE 下多个媒体轨可能共享 transport，重复对象只登记一次
                if transport in self.transports:
                    continue
                identifier = len(self.transports)
                self.transports[transport] = identifier
                # 分配诊断用合成端口，每个 transport 使用不同的 RTP/RTCP 端口对
                base = 5004 + identifier * 4
                entry = {"id": identifier, "rtp_ports": [base, base + 1000],
                         "rtcp_ports": [base + 1, base + 1001], "selected_pairs": []}
                self.manifest["transports"].append(entry)
                self._attach_transport(transport, identifier, entry)
        self.event("transports.attached", streams=[
            {"mid": t.mid, "kind": t.kind, "transport": self.transports[t.sender.transport]}
            for t in pc.getTransceivers()
        ])

    # 替换实例方法并记录原值，供诊断结束时恢复
    # 保存替换前实例方法以及其是否定义在 __dict__，以便正确恢复继承来的方法
    def _replace(self, obj, name, replacement):
        original = getattr(obj, name)
        had_own = name in obj.__dict__
        self.restores.append((obj, name, original, had_own))
        setattr(obj, name, replacement)
        return original

    # 包装明文 RTP/RTCP 的收发及状态事件，抓取加密前或解密后的数据
    def _attach_transport(self, transport, identifier, entry):
        send = transport._send_rtp
        receive_rtp = transport._handle_rtp_data
        receive_rtcp = transport._handle_rtcp_data
        debug = transport._RTCDtlsTransport__log_debug

        # 发送前记录明文并调用原始保护/发送方法；发送异常额外输出事件便于查找实际失败
        async def send_packet(data):
            self.packet(identifier, "tx", data)
            try:
                return await send(data)
            except Exception as exc:
                self.event("send.error", transport=identifier, error=type(exc).__name__, detail=str(exc))
                raise

        # 接收回调在 SRTP 验证解密后、原始解析前记录明文 RTP 或 RTCP
        async def rtp_packet(data, arrival_time_ms):
            self.packet(identifier, "rx", data)
            return await receive_rtp(data, arrival_time_ms=arrival_time_ms)

        async def rtcp_packet(data):
            self.packet(identifier, "rx", data)
            return await receive_rtcp(data)

        # 包装 DTLS 内部调试日志，提取失败及超时事件同时保留原始输出
        def log_debug(message, *args):
            if any(word in message.lower() for word in ("failed", "timeout")):
                self.event("transport.diagnostic", transport=identifier, detail=message % args)
            debug(message, *args)

        # 从 ICE 底层提取获选的连接候选对和当前状态，标记每一条实际传输
        def state_changed(layer):
            emitter = transport if layer == "dtls" else transport.transport
            connection = transport.transport._connection
            entry["selected_pairs"] = [
                {"component": component,
                 "local": str(pair.local_candidate), "remote": str(pair.remote_candidate)}
                for component, pair in connection._nominated.items()
            ]
            self.event(layer + ".statechange", transport=identifier, state=emitter.state,
                       selected_pairs=entry["selected_pairs"])

        # 按当前 transport 实例安装收发与日志包装，关闭时恢复
        self._replace(transport, "_send_rtp", send_packet)
        self._replace(transport, "_handle_rtp_data", rtp_packet)
        self._replace(transport, "_handle_rtcp_data", rtcp_packet)
        self._replace(transport, "_RTCDtlsTransport__log_debug", log_debug)
        self.listen(transport, "statechange", lambda: state_changed("dtls"))
        self.listen(transport.transport, "statechange", lambda: state_changed("ice"))

    # 后台串行消费记录，写入抓包、信令日志和最终清单
    # 后台线程独占抓包和信令日志文件；written 是已写 PCAPNG 媒体记录字节数量
    def _write(self):
        written = 0
        try:
            with (self.directory / "media.pcapng").open("wb") as capture, \
                    (self.directory / "signaling.jsonl").open("w", encoding="utf-8") as signals:
                # 写入 PCAPNG Section Header Block 和 Interface Description Block；101表示原始IP载荷，选项9为纳秒精度
                capture.write(block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)))
                capture.write(block(1, struct.pack("<HHI", 101, 0, 65535)
                                    + option(9, b"\x09") + option(0, b"")))

                # 把排队的媒体记录编码为 PCAPNG 增强包块
                # 内部函数将明文媒体包装成合成 IPv4/UDP 包并包含方向说明等注释
                def write_packet(stamp, data, ports, outbound, comment):
                    nonlocal written
                    packet = datagram(data, outbound, ports)
                    timestamp = stamp["utc_ns"]
                    # 增强包块时间戳分为高低32位，记录截获长度与原始长度，填充到4字节边界
                    record = block(6, struct.pack("<IIIII", 0, timestamp >> 32,
                                                  timestamp & 0xFFFFFFFF, len(packet), len(packet))
                                   + packet + b"\0" * (-len(packet) % 4)
                                   + option(1, comment.encode()) + option(0, b""))
                    capture.write(record)
                    written += len(record)

                # 同步线程阻塞等待队列，直到收到唯一的 STOP 哨兵后结束并刷新文件
                while True:
                    item = self.items.get()
                    if item is STOP:
                        break
                    # 达到字节上限后标志截断并跳过后续记录，不影响真实媒体收发
                    if written >= LIMIT:
                        self.truncated = True
                        continue
                    if item[0] == "sdp":
                        content = item[2].encode()
                        (self.directory / (item[1] + ".sdp")).write_bytes(content)
                        written += len(content)
                    elif item[0] == "event":
                        record = item[1]
                        line = json.dumps(record, ensure_ascii=False)
                        signals.write(line + "\n")
                        written += len(line.encode()) + 1
                    else:
                        _, stamp, identifier, direction, kind, data = item
                        entry = self.manifest["transports"][identifier]
                        comment = json.dumps({**stamp, "transport": identifier, "direction": direction,
                                              "kind": kind, "synthetic": True})
                        write_packet(stamp, data, entry[kind + "_ports"], direction == "tx", comment)
        except Exception as exc:
            self.error = type(exc).__name__ + ": " + str(exc)
            # 说明：会话 %s 的 RTC 抓包失败
            LOG.exception("RTC capture failed for session %s", self.session)
        finally:
            self.manifest.update(dropped_records=self.dropped, truncated=self.truncated,
                                 error=self.error, closed_utc_ns=time.time_ns(), bytes_written=written)
            try:
                (self.directory / "manifest.json").write_text(
                    json.dumps(self.manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                # 说明：无法写入会话 %s 的 RTC 抓包清单
                LOG.exception("Unable to write RTC capture manifest for %s", self.session)

    # 停止接收新诊断并安排写入收尾，恢复包装方法与事件监听
    async def close(self):
        if self.closed:
            return
        self.event("capture.closed", dropped_records=self.dropped, truncated=self.truncated)
        self.closed = True
        for emitter, name, callback in self.listeners:
            emitter.remove_listener(name, callback)
        for obj, name, original, had_own in reversed(self.restores):
            if had_own:
                setattr(obj, name, original)
            else:
                delattr(obj, name)

        # 保证停止时只输出一次弱网模拟汇总
        def finish():
            # writer 写入失败时，不能让它卡在已满的队列上导致 close 一直等待
            # 等待后台队列腾出空间以写入 STOP，在线程退出后 join；阻塞等待由 to_thread 承担
            while self.thread.is_alive():
                try:
                    self.items.put(STOP, timeout=0.1)
                    break
                except queue.Full:
                    continue
            self.thread.join()

        await asyncio.to_thread(finish)
