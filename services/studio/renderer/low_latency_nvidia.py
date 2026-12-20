# 可选混合低延迟 Renderer 的 NVIDIA CUDA 推理端，通过 HTTP 接收二进制模型输入并返回人脸像素
"""可选混合渲染器的 CUDA Wav2Lip 推理工作端。

功能：可选混合渲染器的 CUDA Wav2Lip 推理 worker（HTTP 服务）。
上游：低延迟渲染器通过 HTTP 调用（端口 18090）。
下游：PyTorch、xavatar 的 Wav2Lip 模型定义。
"""
import hashlib  # 标准库 hashlib：哈希摘要
import os  # 标准库 os：环境变量与系统接口
import sys  # 标准库 sys：解释器与模块路径
from collections import OrderedDict  # 标准库 collections：容器类型
from http.server import BaseHTTPRequestHandler, HTTPServer  # 标准库 http.server：简单 HTTP 服务

import numpy as np  # 第三方 NumPy：数组计算
import torch  # 第三方 PyTorch：CUDA 神经网络推理
from torch import nn  # 第三方 PyTorch：CUDA 神经网络推理
from torch.nn.utils import fuse_conv_bn_eval  # 第三方 PyTorch：CUDA 神经网络推理

# 容器将 xavatar 源码挂在 /source，先加入模块搜索路径再导入 Wav2Lip 定义
sys.path.insert(0, "/source")
from models.wav2lip_v2 import Wav2Lip  # xavatar Wav2Lip 模型定义（容器内 /source 路径）

# float32 每元素4字节；HTTP 请求体包含1×1×80×16的Mel及1×6×256×256的人脸数据
MEL_BYTES = 1 * 1 * 80 * 16 * 4
FACE_BYTES = 1 * 6 * 256 * 256 * 4


class Worker:
    def __init__(self):
        # 从 checkpoint 加载权重到 CPU，构造模型并设置 eval 推理模式
        checkpoint = torch.load(os.environ.get("LOW_LATENCY_CHECKPOINT", "/models/wav2lip256.pth"),
                                map_location="cpu", weights_only=True)
        self.model = Wav2Lip().eval()
        # 去掉训练中 DataParallel 产生的 module. 键前缀，使权重匹配当前模型
        self.model.load_state_dict({key.removeprefix("module."): value
                                    for key, value in checkpoint["state_dict"].items()})
        # 融合卷积与 BatchNorm 的推理计算，后续归一化位置替换为空操作，减少推理开销
        for module in self.model.modules():
            block = getattr(module, "conv_block", None)
            if (isinstance(block, nn.Sequential) and len(block) == 2
                    and isinstance(block[0], (nn.Conv2d, nn.ConvTranspose2d))
                    and isinstance(block[1], nn.BatchNorm2d)):
                block[0] = fuse_conv_bn_eval(block[0], block[1], transpose=isinstance(block[0], nn.ConvTranspose2d))
                block[1] = nn.Identity()
        # 把模型移到 CUDA GPU；有序字典保存最近使用的静态人脸编码特征
        self.model.cuda()
        self.cache = OrderedDict()

    # inference_mode 关闭梯度记录，避免推理过程中保留反向传播计算图
    @torch.inference_mode()
    def infer(self, body):
        # 请求体中 Mel 之后的部分是人脸张量，用 SHA256 作为其内容缓存键
        face = body[MEL_BYTES:]
        key = hashlib.sha256(face).digest()
        if key not in self.cache:
            # 按 float32 解释字节并 reshape 到 NCHW 模型布局，复制缓冲并送到 GPU
            tensor = torch.from_numpy(np.frombuffer(face, np.float32).copy().reshape(1, 6, 256, 256)).cuda()
            # 首次遇到某张脸才计算编码器各层特征；以后可复用
            features = []
            for layer in self.model.face_encoder_blocks:
                tensor = layer(tensor)
                features.append(tensor)
            self.cache[key] = features
            # 只缓存最近的4个人脸特征集合，避免长期占用显存
            if len(self.cache) > 4:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        # 音频编码器处理 Mel，解码器在每层拼接反向排列的人脸特征，恢复口型图像
        mel = torch.from_numpy(np.frombuffer(body[:MEL_BYTES], np.float32).copy().reshape(1, 1, 80, 16)).cuda()
        output = self.model.audio_encoder(mel)
        for layer, feature in zip(self.model.face_decoder_blocks, reversed(self.cache[key]), strict=True):
            output = torch.cat((layer(output), feature), dim=1)
        # 输出裁剪到0~1后转8位像素，经过 CHW→HWC、连续内存整理、复制到 CPU 后转成二进制
        return (self.model.output_block(output).clamp(0, 1) * 255).to(torch.uint8).permute(0, 2, 3, 1).contiguous().cpu().numpy().tobytes()


# 启动单进程 HTTP worker，模型只加载一次；请求处理类通过闭包访问 worker
def main():
    worker = Worker()

    class Handler(BaseHTTPRequestHandler):
        # 健康检查仅返回 HTTP 200，不执行模型推理
        def do_GET(self):
            if self.path != "/healthz":
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()

        # 校验请求路径、Content-Length 与实际读取长度，避免将异常数据交给模型
        def do_POST(self):
            if self.path != "/infer" or self.headers.get("Content-Length") != str(MEL_BYTES + FACE_BYTES):
                self.send_error(400)
                return
            data = self.rfile.read(MEL_BYTES + FACE_BYTES)
            if len(data) != MEL_BYTES + FACE_BYTES:
                self.send_error(400)
                return
            # 推理失败转换成503；成功时返回定长 application/octet-stream 响应
            try:
                result = worker.infer(data)
            except (RuntimeError, ValueError):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        def log_message(self, *args):
            pass

    print("CUDA worker ready:", torch.cuda.get_device_name(), flush=True)
    # HTTPServer 监听容器18090端口，serve_forever 持续处理请求
    HTTPServer(("0.0.0.0", 18090), Handler).serve_forever()


if __name__ == "__main__":
    main()
