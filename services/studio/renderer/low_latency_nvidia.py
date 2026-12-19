"""CUDA Wav2Lip worker for the optional hybrid renderer."""
import hashlib
import os
import sys
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import torch
from torch import nn
from torch.nn.utils import fuse_conv_bn_eval

sys.path.insert(0, "/source")
from models.wav2lip_v2 import Wav2Lip

MEL_BYTES = 1 * 1 * 80 * 16 * 4
FACE_BYTES = 1 * 6 * 256 * 256 * 4


class Worker:
    def __init__(self):
        checkpoint = torch.load(os.environ.get("LOW_LATENCY_CHECKPOINT", "/models/wav2lip256.pth"),
                                map_location="cpu", weights_only=True)
        self.model = Wav2Lip().eval()
        self.model.load_state_dict({key.removeprefix("module."): value
                                    for key, value in checkpoint["state_dict"].items()})
        for module in self.model.modules():
            block = getattr(module, "conv_block", None)
            if (isinstance(block, nn.Sequential) and len(block) == 2
                    and isinstance(block[0], (nn.Conv2d, nn.ConvTranspose2d))
                    and isinstance(block[1], nn.BatchNorm2d)):
                block[0] = fuse_conv_bn_eval(block[0], block[1], transpose=isinstance(block[0], nn.ConvTranspose2d))
                block[1] = nn.Identity()
        self.model.cuda()
        self.cache = OrderedDict()

    @torch.inference_mode()
    def infer(self, body):
        face = body[MEL_BYTES:]
        key = hashlib.sha256(face).digest()
        if key not in self.cache:
            tensor = torch.from_numpy(np.frombuffer(face, np.float32).copy().reshape(1, 6, 256, 256)).cuda()
            features = []
            for layer in self.model.face_encoder_blocks:
                tensor = layer(tensor)
                features.append(tensor)
            self.cache[key] = features
            if len(self.cache) > 4:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        mel = torch.from_numpy(np.frombuffer(body[:MEL_BYTES], np.float32).copy().reshape(1, 1, 80, 16)).cuda()
        output = self.model.audio_encoder(mel)
        for layer, feature in zip(self.model.face_decoder_blocks, reversed(self.cache[key]), strict=True):
            output = torch.cat((layer(output), feature), dim=1)
        return (self.model.output_block(output).clamp(0, 1) * 255).to(torch.uint8).permute(0, 2, 3, 1).contiguous().cpu().numpy().tobytes()


def main():
    worker = Worker()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/healthz":
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()

        def do_POST(self):
            if self.path != "/infer" or self.headers.get("Content-Length") != str(MEL_BYTES + FACE_BYTES):
                self.send_error(400)
                return
            data = self.rfile.read(MEL_BYTES + FACE_BYTES)
            if len(data) != MEL_BYTES + FACE_BYTES:
                self.send_error(400)
                return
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
    HTTPServer(("0.0.0.0", 18090), Handler).serve_forever()


if __name__ == "__main__":
    main()
