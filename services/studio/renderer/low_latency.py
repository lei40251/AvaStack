# 可选的双GPU低延迟路径，仅用于静态256×256人脸素材；普通多帧头像继续使用原始 Renderer
"""可选的双 GPU 流式渲染器，仅用于 256×256 的静态头像素材。

功能：可选的双 GPU 低延迟流式渲染器（仅 256×256 静态头像）。
上游：独立进程启动（python -m studio.renderer.low_latency），Studio 通过 Renderer 地址连接。
下游：renderer/protocol.py、renderer/wav2lip_renderer.py。
"""

import asyncio  # 标准库 asyncio：async/await 协程与事件循环
import logging  # 标准库 logging：日志记录
import os  # 标准库 os：环境变量与系统接口
from audioop import rms  # 标准库 audioop：PCM 音频算术
from pathlib import Path  # 标准库 pathlib：文件路径

import aiohttp  # 第三方 aiohttp：异步 HTTP 客户端/服务端
import cv2  # 第三方 OpenCV：图像处理
import numpy as np  # 第三方 NumPy：数组计算
import openvino as ov  # 第三方 OpenVINO：Intel 模型推理
from aiohttp import WSMsgType, web  # 第三方 aiohttp：异步 HTTP 客户端/服务端

from . import wav2lip_renderer as original  # 项目内：同包引用
from .protocol import PAIR_HEADER, PCM_CHUNK_BYTES  # 项目内：渲染协议常量

LOG = logging.getLogger(__name__)
# RAW_PREFIX 是未压缩 YUV 数据的协议标识；低延迟输出尺寸360×640
RAW_PREFIX = b"YUV1"
WIDTH, HEIGHT = 360, 640
# STRIDE 控制每4个配对安排一个锚点推理；LOOKAHEAD 与 EMIT_DELAY 是提前读取/延迟输出的窗口参数
STRIDE = 4
LOOKAHEAD = 5
EMIT_DELAY = 7
ZERO = bytes(PCM_CHUNK_BYTES)


# 查找模型解码器中接收人脸编码特征的 Concat 节点，供拆分并复用静态人脸特征
def face_cuts(model):
    return [node for node in model.get_ordered_ops()
            if node.get_type_name() == "Concat"
            and "face_encoder_blocks" in node.input(1).get_source_output().get_node().friendly_name]


class CachedIntel:
    def __init__(self, path):
        # 读取 OpenVINO 模型并改为单批输入：Mel形状1×1×80×16，人脸1×6×256×256
        core = ov.Core()
        model = core.read_model(path)
        model.reshape({model.input(0): [1, 1, 80, 16], model.input(1): [1, 6, 256, 256]})
        cuts = face_cuts(model)
        if not cuts:
            # 说明：未找到 Wav2Lip 人脸编码器的模型连接（模型图缺少预期节点）
            raise ValueError("Wav2Lip face encoder connections were not found")
        config = {"PERFORMANCE_HINT": "LATENCY", "NUM_STREAMS": "2",
                  "INFERENCE_PRECISION_HINT": ov.Type.f16}
        # 单独编译人脸编码子图，仅接受人脸输入并输出多尺度缓存特征
        encoder = ov.Model([node.input(1).get_source_output() for node in cuts], [model.get_parameters()[1]])
        self.encoder = core.compile_model(encoder, "GPU", config)
        # 复制完整图，将解码端使用的人脸特征改为显式 Parameter 输入，保留 Mel 作为另一输入
        graph = model.clone()
        parameters = []
        for index, node in enumerate(face_cuts(graph)):
            port = node.input(1).get_source_output()
            parameter = ov.opset13.parameter(port.shape, port.element_type, name=f"cache_{index}")
            node.input(1).replace_source_output(parameter.output(0))
            parameters.append(parameter)
        # 编译缓存人脸特征后的 GPU 解码网络，使后续只需要音频与已计算特征
        decoder = ov.Model(graph.get_results(), [graph.get_parameters()[0], *parameters])
        self.decoder = core.compile_model(decoder, "GPU", config)

    # 单次计算静态脸部特征，copy 避免复用 infer_request 后内部缓冲被覆盖
    def features(self, face):
        return [value.copy() for value in self.encoder.create_infer_request().infer([face]).values()]

    # 使用已缓存的多尺度特征完成推理，结果从 CHW 变成 HWC 并转换成0~255像素
    def infer(self, request, mel, features):
        output = request.infer([mel, *features], share_inputs=True)[0]
        return np.clip(output[0].transpose(1, 2, 0) * 255, 0, 255).astype(np.uint8)


class HybridRenderer(original.Renderer):
    def __init__(self, *args, **kwargs):
        # 先初始化普通 Renderer，再附加 Intel GPU 子模型与可选 NVIDIA worker 的 HTTP 地址
        super().__init__(*args, **kwargs)
        self.intel = CachedIntel(Path(os.environ.get("LOW_LATENCY_OV_MODEL", "/models/wav2lip-256-fp16.xml")))
        self.nvidia_url = os.environ.get("LOW_LATENCY_NVIDIA_URL", "http://nvidia:18090")
        # Intel 模型推理用异步锁串行保护，避免多个工作同时使用缓存的推理资源
        self.intel_lock = asyncio.Lock()

    # 将当前短窗口补到 Mel 所需的长度；未来列尚未到达时用最后一个有效特征列补齐
    def features(self, window):
        mel = self.mel(window.ljust(original.WINDOW_CHUNKS * PCM_CHUNK_BYTES, b"\0"))[:1]
        last = min(15, int((LOOKAHEAD * 20 - 25) // 12.5) - 4)
        mel[:, :, :, last + 1:] = mel[:, :, :, last:last + 1]
        return mel

    # 动态头像沿用普通 WebSocket 渲染；静态头像在这个会话内预计算一次人脸特征
    async def stream(self, request, *, avatar=None):
        avatar = avatar if avatar is not None else self.avatar
        if len(avatar.indices) != 1:
            return await super().stream(request, avatar=avatar)
        # 获取完整图、脸框与6通道模型输入，face[None] 为其增加批次维
        full, (y1, y2, x1, x2), face = avatar.frame(0)
        face = np.ascontiguousarray(face[None])
        async with self.intel_lock:
            cached = await asyncio.to_thread(self.intel.features, face)
        inference = self.intel.decoder.create_infer_request()
        # 准备固定待机头像及 WS；chunks 用按20ms块号索引的字典保存短期音频历史
        idle = cv2.resize(original.stream_frame(full), (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        ws = web.WebSocketResponse(max_msg_size=PCM_CHUNK_BYTES + 1, heartbeat=15)
        await ws.prepare(request)
        chunks = {index: ZERO for index in range(-original.LEFT, 0)}
        # anchors 保存真正模型推理得到的锚点帧；容量1的 jobs 队列优先推理新锚点
        anchors = {}
        jobs = asyncio.Queue(maxsize=1)
        raw_frames = request.query.get("raw") == "1"
        received = sequence = 0
        last = idle
        stats = {"intel": 0, "nvidia": 0, "held": 0, "inserted": 0}

        # 把模型输出的脸部贴回整图，用嘴部权重融合，最后缩放至低延迟输出大小
        def compose(prediction):
            canvas = full.copy()
            size = (x2 - x1, y2 - y1)
            patch = cv2.resize(prediction, size)
            canvas[y1:y2, x1:x2] = cv2.blendLinear(patch, full[y1:y2, x1:x2], *original.mouth_weights(*size))
            return cv2.resize(original.stream_frame(canvas), (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)

        # 两个工作协程消费同一 jobs 队列，一个用 Intel 本地推理，另一个发 HTTP 请求到 NVIDIA
        async def worker(name, http):
            while True:
                index, window = await jobs.get()
                try:
                    # Mel 提取和人脸推理可能阻塞，交给工作线程；NVIDIA 则由异步 HTTP 等待结果
                    mel = await asyncio.to_thread(self.features, window)
                    if name == "intel":
                        async with self.intel_lock:
                            prediction = await asyncio.to_thread(self.intel.infer, inference, mel, cached)
                    else:
                        # NVIDIA 请求体先是 Mel 的连续 float32 bytes，紧接着人脸输入；返回256×256×3的无符号像素
                        async with http.post(self.nvidia_url + "/infer", data=mel.tobytes() + face.tobytes()) as response:
                            response.raise_for_status()
                            prediction = np.frombuffer(await response.read(), np.uint8).reshape(256, 256, 3)
                    picture = await asyncio.to_thread(compose, prediction)
                    # 只缓存尚可能被后续播放使用的锚点，过期推理即使成功也不再保留
                    if index >= sequence - 8:
                        anchors[index] = picture
                    stats[name] += 1
                except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError):
                    LOG.exception("%s low-latency inference failed", name)

        # 一个配对包含两块20ms PCM，缺失块使用静音补齐
        def pair(index):
            return chunks.get(index * 2, ZERO) + chunks.get(index * 2 + 1, ZERO)

        # 静音直接回待机头像；有真实锚点帧则优先使用
        def picture_at(index, pcm):
            nonlocal last
            if rms(pcm, 2) < original.IDLE_RMS:
                last = idle
            elif index in anchors:
                last = anchors[index]
            else:
                # 没有目标锚点时取前后邻近推理结果，使用线性加权插值生成中间帧
                past = sorted(key for key in anchors if key < index)
                future = sorted(key for key in anchors if key > index)
                if past and future:
                    a, b = past[-1], future[0]
                    alpha = (index - a) / (b - a)
                    last = cv2.addWeighted(anchors[a], 1 - alpha, anchors[b], alpha, 0)
                    stats["inserted"] += 1
                # 还没有未来锚点且靠近最近两帧时做有限外推，否则继续保持上一张
                elif len(past) >= 2 and index - past[-1] <= 2:
                    a, b = past[-2:]
                    alpha = min(0.5, (index - b) / (b - a))
                    last = cv2.addWeighted(anchors[b], 1 + alpha, anchors[a], -alpha, 0)
                    stats["inserted"] += 1
                else:
                    stats["held"] += 1
            return last

        # emit 将当前序号的 PCM 和图片组合发送，按设置输出 YUV420p 或 JPEG
        async def emit():
            nonlocal sequence
            pcm = pair(sequence)
            picture = picture_at(sequence, pcm)
            if raw_frames:
                yuv = cv2.cvtColor(picture, cv2.COLOR_BGR2YUV_I420)
                payload = RAW_PREFIX + yuv.tobytes()
            else:
                success, jpeg = await asyncio.to_thread(cv2.imencode, ".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 85])
                if not success:
                    # 说明：无法编码低延迟帧
                    raise ValueError("Cannot encode low-latency frame")
                payload = jpeg.tobytes()
            await ws.send_bytes(PAIR_HEADER.pack(sequence) + pcm + payload)
            # 递增序号并清理已远离播放位置的历史 PCM 与锚点，限制会话内存
            sequence += 1
            for key in tuple(chunks):
                if key < sequence * 2 - original.LEFT:
                    del chunks[key]
            for key in tuple(anchors):
                if key < sequence - 8:
                    del anchors[key]

        # 使用独立 HTTP 连接池给 NVIDIA 请求设置3秒超时，并启动两个并行推理消费者
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as http:
            tasks = [asyncio.create_task(worker(name, http)) for name in ("intel", "nvidia")]
            try:
                async for message in ws:
                    # 收到 end 文本指令时发完尚未输出的音画，再回复 done
                    if message.type == WSMsgType.TEXT and message.data == "end":
                        while sequence < received // 2:
                            await emit()
                        await ws.send_str("done")
                        break
                    # 只接受恰好一块 PCM 大小的二进制消息，其他输入按协议错误关闭
                    if message.type != WSMsgType.BINARY or len(message.data) != PCM_CHUNK_BYTES:
                        await ws.close(code=1003)
                        break
                    chunks[received] = message.data
                    received += 1
                    # 等足够的音频前瞻后，每间隔固定配对数选择一个新锚点任务
                    anchor_chunk = received - (LOOKAHEAD - original.LEFT)
                    if anchor_chunk >= 0 and anchor_chunk % (2 * STRIDE) == 0:
                        anchor = anchor_chunk // 2
                        if rms(pair(anchor), 2) >= original.IDLE_RMS:
                            window = b"".join(chunks.get(key, ZERO) for key in
                                              range(anchor_chunk - original.LEFT, received))
                            # 推理消费者来不及时主动丢掉旧任务并保留最近任务，限制实时延迟
                            if jobs.full():
                                jobs.get_nowait()
                            jobs.put_nowait((anchor, window))
                        else:
                            anchors[anchor] = idle
                    # 只有音频前瞻达到设定的播放延迟后才输出下一组配对
                    if received >= (sequence + EMIT_DELAY + 1) * 2:
                        await emit()
            # 连接结束时取消两个推理工作协程并等待资源回收，输出每种推理/插帧的累计次数
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                # 说明：低延迟流统计信息：%s
                LOG.info("Low-latency stream: %s", stats)
        return ws


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # 用 HybridRenderer 替换普通入口引用的 Renderer 类，复用相同的命令行和 HTTP 路由定义
    original.Renderer = HybridRenderer
    original.main()
