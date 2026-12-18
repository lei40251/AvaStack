# 为视频纠错头预留包长空间，拆分已有 VP8/H264 载荷
# 保留载荷描述与分片边界语义，使接收端仍能还原原始编码数据
"""Reserve RTP/SRTP and repair-header space without changing codec bitstreams"""


# 按 H264 聚合或分片格式拆分大载荷，保留 NAL 边界和分片头标志
def split_h264(payload, limit):
    if len(payload) <= limit:
        return [payload]
    kind = payload[0] & 31
    if kind == 24:
        output = []
        offset = 1
        while offset + 2 <= len(payload):
            size = int.from_bytes(payload[offset : offset + 2], "big")
            offset += 2
            if not size or offset + size > len(payload):
                raise ValueError("Invalid H264 STAP-A")
            output.extend(split_h264(payload[offset : offset + size], limit))
            offset += size
        if offset != len(payload):
            raise ValueError("Truncated H264 STAP-A")
        return output
    if kind == 28:
        indicator, header, data = payload[0], payload[1], payload[2:]
        start, end = header & 128, header & 64
        nal = header & 31
    elif 1 <= kind <= 23:
        indicator, header, data = (payload[0] & 224) | 28, payload[0], payload[1:]
        start, end, nal = 128, 64, kind
    else:
        raise ValueError("Unsupported large H264 payload")
    pieces = [data[i : i + limit - 2] for i in range(0, len(data), limit - 2)]
    return [
        bytes([indicator, nal | (start if i == 0 else 0) | (end if i == len(pieces) - 1 else 0)]) + piece
        for i, piece in enumerate(pieces)
    ]


# 拆分 VP8 载荷并复制必要描述符，仅首分片保留分区开始标志
def split_vp8(payload, limit):
    from aiortc.codecs.vpx import VpxPayloadDescriptor

    descriptor, data = VpxPayloadDescriptor.parse(payload)
    size = limit - len(bytes(descriptor))
    pieces = []
    for i in range(0, len(data), size):
        if i:
            descriptor.partition_start = 0
        pieces.append(bytes(descriptor) + data[i : i + size])
    return pieces


# 包装编码输出以缩小媒体包，为后续添加纠错封装预留字节
def reserve_repair_space(sender, codec):
    original = sender._next_encoded_frame

    # 取得一帧编码结果，对需要拆分的载荷重建较小分片
    async def next_frame(parameters):
        frame = await original(parameters)
        if frame is None:
            return frame
        output = []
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
