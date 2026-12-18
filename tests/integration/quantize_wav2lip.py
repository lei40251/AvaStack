"""用实际头像和 16 kHz 单声道 PCM 录音校准 OpenVINO INT8。"""

import argparse
import wave
from pathlib import Path

import nncf
import numpy as np
import openvino as ov

from studio.renderer.protocol import PCM_CHUNK_BYTES, SAMPLE_RATE
from studio.renderer.wav2lip_renderer import Avatar, Mel, WINDOW_CHUNKS


def quantize(model_path, avatar_path, audio_path, output_path):
    avatar = Avatar(avatar_path)
    mel = Mel()
    with wave.open(str(audio_path), "rb") as source:
        if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError("Calibration WAV must contain 16 kHz mono s16le PCM")
        audio = source.readframes(source.getnframes())
    window = WINDOW_CHUNKS * PCM_CHUNK_BYTES
    if len(audio) < window:
        raise ValueError("Calibration recording is too short")
    count = 48
    offsets = np.linspace(0, (len(audio) - window) // PCM_CHUNK_BYTES, count, dtype=int)

    def features(item):
        index, offset = item
        start = int(offset) * PCM_CHUNK_BYTES
        faces = np.stack([avatar.frame(avatar.frame_index(index * 2 + i))[2] for i in range(2)])
        return [mel(audio[start:start + window]), faces]

    model = ov.Core().read_model(model_path)
    calibration = nncf.Dataset(list(enumerate(offsets)), features)
    result = nncf.quantize(model, calibration, subset_size=count, target_device=nncf.TargetDevice.GPU)
    ov.save_model(result, output_path, compress_to_fp16=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "avatar", "audio", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    quantize(args.model, args.avatar, args.audio, args.output)
