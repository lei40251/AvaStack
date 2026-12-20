# 为视频纠错头预留包长空间，拆分已有 VP8/H264 载荷
# 保留载荷描述与分片边界语义，使接收端仍能还原原始编码数据
"""为 RTP/SRTP 与修复头预留包空间，不改动编解码码流本身

功能：为 RTP/SRTP 与修复头预留包空间，拆分已有 VP8/H264 载荷。
上游：rtc/extended_media.py。
下游：无项目内导入。
"""


# 按 H264 聚合或分片格式拆分大载荷，保留 NAL 边界和分片头标志
# H264 RTP 大载荷拆分；limit 是纠错封装后的单个媒体 RTP payload 上限
def split_h264(payload, limit):
    if len(payload) <= limit:
        return [payload]
    # 低5位为 NAL 类型，24 为 STAP-A 多 NAL 聚合，28 为 FU-A 分片
    kind = payload[0] & 31
    if kind == 24:
        output = []
        offset = 1
        # STAP-A 每个 NAL 前有2字节大端长度，逐个取出并递归按上限拆包
        while offset + 2 <= len(payload):
            size = int.from_bytes(payload[offset : offset + 2], "big")
            offset += 2
            if not size or offset + size > len(payload):
                # 说明：无效的 H264 STAP-A 聚合包
                raise ValueError("Invalid H264 STAP-A")
            output.extend(split_h264(payload[offset : offset + size], limit))
            offset += size
        if offset != len(payload):
            # 说明：H264 STAP-A 数据被截断
            raise ValueError("Truncated H264 STAP-A")
        return output
    # 已有 FU-A 取出指示字节及分片头，继承开始/结束位及原 NAL 类型
    if kind == 28:
        indicator, header, data = payload[0], payload[1], payload[2:]
        start, end = header & 128, header & 64
        nal = header & 31
    # 普通单个 NAL 超限时构造 FU-A 指示字节，保留原禁止位与 NRI 重要度
    elif 1 <= kind <= 23:
        indicator, header, data = (payload[0] & 224) | 28, payload[0], payload[1:]
        start, end, nal = 128, 64, kind
    else:
        # 说明：不支持的超大 H264 载荷
        raise ValueError("Unsupported large H264 payload")
    # 2字节用于 FU-A 头；仅第一个子分片可保留 S 位，最后一个子分片可保留 E 位
    pieces = [data[i : i + limit - 2] for i in range(0, len(data), limit - 2)]
    return [
        bytes([indicator, nal | (start if i == 0 else 0) | (end if i == len(pieces) - 1 else 0)]) + piece
        for i, piece in enumerate(pieces)
    ]


# 拆分 VP8 载荷并复制必要描述符，仅首分片保留分区开始标志
# VP8 分片既需保留压缩码流，也需在每块前面保留原 RTP 载荷描述符
def split_vp8(payload, limit):
    from aiortc.codecs.vpx import VpxPayloadDescriptor  # 第三方 aiortc：WebRTC 协议实现

    descriptor, data = VpxPayloadDescriptor.parse(payload)
    # 扣除 VP8 描述符长度后才是可以装载实际编码数据的大小
    size = limit - len(bytes(descriptor))
    pieces = []
    for i in range(0, len(data), size):
        # 后续分片清除 partition_start，接收端依 RTP 描述符重组编码分区
        if i:
            descriptor.partition_start = 0
        pieces.append(bytes(descriptor) + data[i : i + size])
    return pieces


# 包装编码输出以缩小媒体包，为后续添加纠错封装预留字节
# 包装当前 Sender 获取编码输出的方法，在重新分片后仍由原 aiortc 赋 RTP 时间戳和序号
def reserve_repair_space(sender, codec):
    original = sender._next_encoded_frame

    # 取得一帧编码结果，对需要拆分的载荷重建较小分片
    async def next_frame(parameters):
        frame = await original(parameters)
        if frame is None:
            return frame
        output = []
        # 小载荷原样保留，超过1100字节时按 H264或VP8 规则拆分，预留纠错扩展与加密头空间
        for payload in frame.payloads:
            if len(payload) <= 1100:
                output.append(payload)
            elif codec == "video/VP8":
                output.extend(split_vp8(payload, 1100))
            elif codec == "video/H264":
                output.extend(split_h264(payload, 1100))
            else:
                output.append(payload)
        frame.payloads = output
        return frame

    sender._next_encoded_frame = next_frame
