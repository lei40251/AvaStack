"""固定录音的 Opus 包级基线。按模拟到达时间排序，走 Studio 的实际乱序缓冲和解码器。"""
import hashlib
import json
import random
import wave
from pathlib import Path

import aiortc
import av

from test_media_resilience import encode
from test_opus_receive import receive

ROOT = Path(__file__).resolve().parents[2]
SEED = 20261205


def scenarios(size):
    indices = list(range(size))
    # 保护预热和末包，保证末次丢包能由后续包揭示。
    for percent in (0, 5, 10, 20, 30):
        rng = random.Random(SEED)
        lost = {i for i in range(50, size - 1) if rng.random() < percent / 100}
        yield f"random_{percent}", [i for i in indices if i not in lost]
    for length in range(2, 6):
        lost = {i + j for i in range(50, size - length, 5 * length) for j in range(length)}
        yield f"burst_{length}", [i for i in indices if i not in lost]
    for peak in (20, 50, 100, 150):
        rng = random.Random(SEED)
        yield f"jitter_{peak}ms", sorted(indices, key=lambda i: i * 20 + (rng.random() * peak if i >= 50 else 0))
    order = indices.copy()
    for i in range(50, size - 1, 10):
        order[i], order[i + 1] = order[i + 1], order[i]
    yield "reorder", order
    yield "duplicate", [i for i in indices for _ in range(2 if i >= 50 and i % 10 == 0 else 1)]
    yield "late_200ms", sorted(indices, key=lambda i: i * 20 + (200 if i >= 50 and i % 20 == 0 else 0))


def measure(packets, name, order):
    frames, stats = receive(packets, order=order)
    unique = len(set(order))
    late = unique - stats["decoded_packets"]
    lost = len(packets) - unique
    fec = stats["fec_frames"]
    plc = stats["plc_samples"] // 960
    contiguous = all(f.pts == i * 960 and f.samples == 960 for i, f in enumerate(frames))
    if (not contiguous or len(frames) != len(packets) or stats["errors"] or stats["resets"]
            or late < 0 or fec + plc != lost + late):
        raise RuntimeError(f"{name}: 输出时钟或包计数异常，{len(frames)} 帧，{stats}")
    if name in ("random_0", "duplicate", "reorder") and late:
        raise RuntimeError(f"{name}: 意外丢弃 {late} 包")
    return dict(scenario=name, injected_loss=lost, duplicates=len(order) - unique,
                late_discarded=late, decoded=stats["decoded_packets"], fec=fec, plc=plc,
                output_frames=len(frames), contiguous_pts=contiguous)


def run():
    source = ROOT / "tests/fixtures/smoke-input.wav"
    with wave.open(str(source)) as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (22050, 1, 2):
            raise ValueError("需要 22050 Hz 单声道 s16le 样本")
        pcm = wav.readframes(wav.getnframes()) * 8
    packets = encode(pcm, True)
    if len(packets) < 500:
        raise RuntimeError("固定样本过短")
    rows = [measure(packets, name, order) for name, order in scenarios(len(packets))]
    report = dict(seed=SEED, sha256=hashlib.sha256(source.read_bytes()).hexdigest(), packets=len(packets),
                  aiortc=aiortc.__version__, av=av.__version__, scenarios=rows)
    target = ROOT / ".local/weaknet/rtp-audio.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(target)


if __name__ == "__main__":
    run()
