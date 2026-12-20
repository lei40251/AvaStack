# RED、ULPFEC 与单保护 SSRC 的 FlexFEC 编解包及异或恢复
# 只在一个校验方程恰好缺少一个原包时恢复；有界缓存限制历史包与待解方程的内存占用
"""有界的 RFC 2198 / RFC 5109 与 WebRTC flexfec-03 线格式原语

功能：RED / ULPFEC / FlexFEC 的编解包与异或恢复原语。
上游：rtc/extended_media.py。
下游：无项目内导入。
"""

# struct 用于在 Python 数值与网络字节序之间转换，格式中的 ! 表示网络大端字节序
import struct  # 标准库 struct：二进制打包/解包
from collections import OrderedDict  # 标准库 collections：容器类型


# 将主载荷及可选历史载荷编码为 RED，写入冗余块的时间戳偏移和长度
def red_pack(primary_pt, payload, previous=()):
    # RED（冗余编码）将当前主数据与以前的数据组合发送，接收端可借历史数据补回丢包
    headers, bodies = bytearray(), bytearray()
    for pt, offset, data in previous:
        # offset 是 RTP 时间戳差，冗余块头只能容纳14位时间差和10位长度
        if not 0 < offset < 16384 or len(data) > 1023:
            continue
        # | 是按位或，<< 是左移；高位1表示后面还有一个块头
        headers += bytes([0x80 | pt]) + struct.pack("!I", (offset << 10) | len(data))[1:]
        bodies += data
    return bytes(headers) + bytes([primary_pt]) + bytes(bodies) + payload


# 逐项校验 RED 头与块长，返回主 PT、主载荷和冗余块列表
def red_unpack(payload):
    headers, offset = [], 0
    while True:
        if offset >= len(payload):
            # 说明：RED 报文头被截断
            raise ValueError("Truncated RED header")
        # & 127 保留低7位，即 PT（Payload Type，载荷类型编号）
        pt = payload[offset] & 127
        if not payload[offset] & 128:
            offset += 1
            break
        if offset + 4 > len(payload):
            # 说明：RED 冗余头被截断
            raise ValueError("Truncated RED redundant header")
        # 把3字节头转换成整数，高14位是时间差、低10位是块长度
        bits = int.from_bytes(payload[offset + 1 : offset + 4], "big")
        headers.append((pt, bits >> 10, bits & 1023))
        if len(headers) > 8:
            # 说明：RED 块数量过多
            raise ValueError("Too many RED blocks")
        offset += 4
    blocks = []
    # 先读完各块头才知道每块数据的长度，因此再从头部结束位置依次提取
    for block_pt, delta, size in headers:
        if offset + size > len(payload):
            # 说明：RED 块被截断
            raise ValueError("Truncated RED block")
        blocks.append((block_pt, delta, payload[offset : offset + size]))
        offset += size
    return pt, payload[offset:], blocks


# 对受保护 RTP 头字段和头后数据逐字节异或，生成恢复头与校验载荷
def parity(packets):
    if not 1 <= len(packets) <= 48:
        # 说明：FEC 分组无效
        raise ValueError("Invalid FEC group")
    # RTP 基本头为12字节，校验体按最长的头后数据分配，短包未覆盖的部分相当于补零
    length = max(len(p) - 12 for p in packets)
    h = bytearray(8)
    body = bytearray(length)
    for p in packets:
        if len(p) < 12 or len(p) > 1500 or p[0] >> 6 != 2:
            # 说明：受保护的 RTP 包无效
            raise ValueError("Invalid protected RTP packet")
        # ^= 是逐位异或赋值，同一值异或两次会抵消，因此有一份校验和其他原包就能恢复一个未知包
        h[0] ^= p[0] & 63
        h[1] ^= p[1]
        n = len(p) - 12
        h[2] ^= n >> 8
        h[3] ^= n & 255
        for i in range(4):
            h[4 + i] ^= p[4 + i]
        for i, value in enumerate(p[12:]):
            body[i] ^= value
    return bytes(h), bytes(body)


# 根据受保护包的回绕序号差生成 ULPFEC 或单 SSRC FlexFEC 掩码和校验体
def fec_pack(packets, flex=False):
    first = struct.unpack_from("!H", packets[0], 2)[0]
    # RTP 包序号为16位，& 65535 处理从65535回到0的情况
    offsets = [(struct.unpack_from("!H", p, 2)[0] - first) & 65535 for p in packets]
    h, body = parity(packets)
    if max(offsets) >= 48:
        # 说明：FEC 保护窗口过大
        raise ValueError("FEC window too large")
    if flex:
        # flexfec-03 单保护 SSRC；K=1 表示第一个 15 位掩码结束
        mask = bytearray()
        base = 0
        # FlexFEC 使用带结束位的可变长度序号掩码，每个有效位代表一个被保护的原包
        for size in (2, 4, 8):
            capacity = size * 8 - 1
            terminal = max(offsets) < base + capacity
            value = (1 << (size * 8 - 1)) if terminal else 0
            value |= sum(1 << (capacity - 1 - (i - base)) for i in offsets if base <= i < base + capacity)
            mask += value.to_bytes(size, "big")
            if terminal:
                break
            base += capacity
        return h + bytes([1, 0, 0, 0]) + packets[0][8:12] + struct.pack("!H", first) + mask + body
    # ULPFEC 依据受保护包序号跨度选择16或48位掩码
    long = max(offsets) >= 16
    mask = sum(1 << ((47 if long else 15) - i) for i in offsets).to_bytes(6 if long else 2, "big")
    return (
        bytes([h[0] | (64 if long else 0), h[1]])
        + struct.pack("!H", first)
        + h[4:8]
        + h[2:4]
        + struct.pack("!H", len(body))
        + mask
        + body
    )


# 校验并解析 FEC 布局、序号掩码及校验体，拒绝不支持或截断的报文
# FEC（前向纠错）接收端不必等待重传即可尝试用校验数据恢复丢失的原包
def fec_unpack(data, ssrc=None, flex=False):
    if flex:
        if len(data) < 20 or data[0] & 192 or data[8] != 1 or any(data[9:12]):
            # 说明：不支持或被截断的 flexfec-03 报文
            raise ValueError("Unsupported/truncated flexfec-03")
        ssrc = struct.unpack_from("!I", data, 12)[0]
        base = struct.unpack_from("!H", data, 16)[0]
        bits = []
        end = 18
        for size in (2, 4, 8):
            if end + size > len(data):
                # 说明：FlexFEC 掩码被截断
                raise ValueError("Truncated FlexFEC mask")
            value = int.from_bytes(data[end : end + size], "big")
            # 最高位指出本段掩码是否结束，其余位依次对应各包序号偏移
            terminal = bool(value & (1 << (size * 8 - 1)))
            bits.extend((value >> (size * 8 - 2 - i)) & 1 for i in range(size * 8 - 1))
            end += size
            if terminal:
                break
        # Python 的 for-else 在循环未被 break 中断时执行else
        else:
            raise ValueError("Unterminated FlexFEC mask")
        h = data[:8]
        body = data[end:]
    else:
        if len(data) < 14 or data[0] & 128:
            # 说明：ULPFEC 数据无效
            raise ValueError("Invalid ULPFEC")
        size = 6 if data[0] & 64 else 2
        if len(data) < 12 + size:
            # 说明：ULPFEC 掩码被截断
            raise ValueError("Truncated ULPFEC mask")
        base = struct.unpack_from("!H", data, 2)[0]
        length = struct.unpack_from("!H", data, 10)[0]
        if len(data) < 12 + size + length:
            # 说明：ULPFEC 校验数据被截断
            raise ValueError("Truncated ULPFEC parity")
        value = int.from_bytes(data[12 : 12 + size], "big")
        bits = [(value >> (size * 8 - 1 - i)) & 1 for i in range(size * 8)]
        h = bytes([data[0] & 63, data[1]]) + data[8:10] + data[4:8]
        body = data[12 + size : 12 + size + length]
    # 只保留掩码中为1的序号，并还原为16位循环编号
    sequences = [(base + i) & 65535 for i, b in enumerate(bits) if b]
    if not sequences or len(body) > 1488:
        # 说明：FEC 保护关系无效
        raise ValueError("Invalid FEC protection")
    return ssrc, sequences, h, body


# 保存原媒体包和待解校验方程，限制历史规模并迭代恢复
class FecCache:
    def __init__(self):
        # OrderedDict 保留插入顺序，便于按先进先出删除旧媒体包
        self.media = OrderedDict()
        self.pending = []

    # 缓存以 SSRC 和序号标识的原包，超过上限时淘汰最旧记录
    def add_media(self, ssrc, seq, data):
        self.media[(ssrc, seq)] = data
        while len(self.media) > 512:
            self.media.popitem(last=False)

    # 解析并保存有限数量的校验方程，然后尝试恢复缺失原包
    def add_fec(self, data, ssrc=None, flex=False):
        self.pending.append(fec_unpack(data, ssrc, flex))
        self.pending = self.pending[-48:]
        return self.recover()

    # 迭代求解恰好缺一个包的校验方程，新恢复的包可继续解开其他方程
    def recover(self):
        recovered = []
        for _ in range(48):
            progress = False
            # [:] 创建列表副本，允许遍历时删除原列表中的已解决方程
            for item in self.pending[:]:
                ssrc, seqs, h, body = item
                missing = [seq for seq in seqs if (ssrc, seq) not in self.media]
                if not missing:
                    self.pending.remove(item)
                    continue
                # 若有两个以上未知包，仅有一条异或方程无法确定各包内容，留待后续收到更多原包
                if len(missing) != 1:
                    continue
                headers = bytearray(h)
                payload = bytearray(body)
                valid = True
                for seq in seqs:
                    if seq == missing[0]:
                        continue
                    p = self.media[(ssrc, seq)]
                    if len(p) - 12 > len(payload):
                        valid = False
                        break
                    # 依次异或每个已知包，抵消它们对校验数据的贡献
                    headers[0] ^= p[0] & 63
                    headers[1] ^= p[1]
                    length = len(p) - 12
                    headers[2] ^= length >> 8
                    headers[3] ^= length & 255
                    for i in range(4):
                        headers[4 + i] ^= p[4 + i]
                    for i, b in enumerate(p[12:]):
                        payload[i] ^= b
                # 从恢复头中读取未知包的原始数据长度，去掉补零部分
                length = int.from_bytes(headers[2:4], "big")
                if not valid or length > len(payload):
                    self.pending.remove(item)
                    continue
                # 重建 RTP 固定头（版本、序号、时间戳与SSRC）并拼上恢复后的数据
                raw = (
                    bytes([128 | headers[0], headers[1]])
                    + struct.pack("!H", missing[0])
                    + bytes(headers[4:8])
                    + struct.pack("!I", ssrc)
                    + bytes(payload[:length])
                )
                # 缓存恢复出的包，可继续作为其他校验方程的已知条件
                self.add_media(ssrc, missing[0], raw)
                self.pending.remove(item)
                recovered.append(raw)
                progress = True
            # 本轮没有新的包被恢复时停止，避免无效循环
            if not progress:
                break
        return recovered


# 结合时间戳跨度、历史包和填充序号推断 RED 冗余块对应的真实媒体序号
def red_sequence(sequence, timestamp, delta, duration, last_sequence, last_timestamp, padding):
    # 只有时间差为整帧倍数、历史跨度合理时才推断 RED 原包序号
    if duration <= 0 or delta % duration or delta // duration > 48:
        return None
    media_span = (timestamp - last_timestamp) & 0xFFFFFFFF
    wire_span = (sequence - last_sequence) & 65535
    if wire_span >= 32768 or media_span % duration:
        return None
    # RTP 填充探测包也可能占用序号，但不推进真实媒体时间戳
    pads = sum(0 < ((seq - last_sequence) & 65535) < wire_span for seq in padding)
    if wire_span != media_span // duration + pads:
        return None
    # 根据冗余时间差向前回溯原包序号，跳过已知填充包
    for _ in range(delta // duration):
        sequence = (sequence - 1) & 65535
        steps = 0
        while sequence in padding:
            sequence = (sequence - 1) & 65535
            steps += 1
            if steps > 512:
                return None
    return sequence
