# 本机 CPU 演示的统一命令入口
# 先解析两份 Compose 的合并结果，再检查模型与本地镜像；构建仅在 build 子命令中执行
"""Local CPU demo commands: runtime startup never builds or downloads dependencies"""

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_IMAGE = "xavatar-studio/studio:0.1.1"
PYTHON_IMAGE = "python:3.12-slim-bookworm"
BUILD_SERVICES = ("studio", "melotts", "mosstts", "kokoro", "qwen")
ENTRIES = ("studio", "studio-moss", "studio-kokoro")
MODEL_FILES = {
    ("funasr", "/models"): (
        "asr/model_quant.onnx", "asr/config.yaml", "asr/am.mvn", "asr/tokens.json",
        "online/model_quant.onnx", "online/decoder_quant.onnx", "online/config.yaml",
        "online/am.mvn", "online/tokens.json", "vad/model_quant.onnx",
        "vad/config.yaml", "vad/am.mvn", "punc/model_quant.onnx",
        "punc/config.yaml", "punc/tokens.json",
    ),
    ("melotts", "/models/melotts"): (
        "model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "number.fst", "date.fst",
    ),
    ("qwen", "/models/qwen"): (
        "model.safetensors", "config.json", "tokenizer.json", "tokenizer_config.json",
    ),
    ("kokoro", "/models/kokoro"): (
        "config.json", "kokoro-v1_1-zh.pth", "voices/zf_001.pt",
    ),
    ("mosstts", "/models/mosstts"): (
        "MOSS-TTS-Nano-100M-ONNX/browser_poc_manifest.json",
        "MOSS-TTS-Nano-100M-ONNX/tts_browser_onnx_meta.json",
        "MOSS-TTS-Nano-100M-ONNX/tokenizer.model",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_prefill.onnx",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_decode_step.onnx",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_global_shared.data",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_local_shared.data",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_local_decoder.onnx",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_local_cached_step.onnx",
        "MOSS-TTS-Nano-100M-ONNX/moss_tts_local_fixed_sampled_frame.onnx",
        "MOSS-Audio-Tokenizer-Nano-ONNX/codec_browser_onnx_meta.json",
        "MOSS-Audio-Tokenizer-Nano-ONNX/moss_audio_tokenizer_encode.onnx",
        "MOSS-Audio-Tokenizer-Nano-ONNX/moss_audio_tokenizer_encode.data",
        "MOSS-Audio-Tokenizer-Nano-ONNX/moss_audio_tokenizer_decode_full.onnx",
        "MOSS-Audio-Tokenizer-Nano-ONNX/moss_audio_tokenizer_decode_step.onnx",
        "MOSS-Audio-Tokenizer-Nano-ONNX/moss_audio_tokenizer_decode_shared.data",
    ),
}


# 组合基础与演示 Compose 文件，同时启用 MOSS、Kokoro 两个可选入口
def compose():
    return [
        "docker", "compose", "-p", "xavatar-studio-demo",
        "-f", "compose.yaml", "-f", "compose.demo.yaml",
        "--profile", "moss", "--profile", "kokoro",
    ]


# 在项目根目录执行命令，非零退出码交由调用方统一处理
def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


# 先确认 Docker 可用，再读取合并并展开变量后的有效服务配置
def configuration():
    run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True)
    return json.loads(run(compose() + ["config", "--format", "json"],
                          capture_output=True, text=True).stdout)


# 只检查本地镜像是否存在，忽略命令输出，不触发镜像下载
def image_exists(image):
    return subprocess.run(
        ["docker", "image", "inspect", image], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0


# 去重后并发检查镜像，按排序后的稳定顺序返回缺失项
def missing_images(images):
    images = sorted(set(images))
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [image for image, exists in zip(images, pool.map(image_exists, images)) if not exists]


# 按服务挂载目标定位宿主机模型目录，逐项检查必需文件存在且非空
def model_problems(config):
    problems = []
    for (service, destination), names in MODEL_FILES.items():
        mounts = config["services"][service].get("volumes", [])
        mount = next((item for item in mounts
                      if item.get("type") == "bind" and item["target"] == destination), None)
        if mount is None:
            problems.append(f"{service} 未挂载模型目录 {destination}")
            continue
        folder = Path(mount["source"])
        if not folder.is_absolute():
            folder = ROOT / folder
        for name in names:
            path = folder / name
            if not path.is_file() or path.stat().st_size == 0:
                problems.append(f"缺少模型文件 {path}")
    return problems


# 汇总启动前依赖问题，打印所有缺失项并返回是否允许继续启动
def check(config):
    problems = model_problems(config)
    images = (service["image"] for service in config["services"].values())
    for image in missing_images(images):
        problems.append(f"缺少本地镜像 {image}")
    if problems:
        print("\n".join(problems), file=sys.stderr)
        print("未构建、未下载、未启动服务。先恢复缺少的模型或镜像；"
              "自建镜像可用 bash bin/tts-groups build 补齐。", file=sys.stderr)
        return False
    print("三个入口的模型文件和本地镜像齐全")
    return True


# 解析显式或缺失的构建目标，检查基础镜像与离线 wheel 后再执行构建
def build(config, requested):
    allowed = ("base", *BUILD_SERVICES)
    if requested == ["all"]:
        requested = list(allowed)
    unknown = set(requested) - set(allowed)
    if unknown:
        raise ValueError("可构建目标: " + ", ".join((*allowed, "all")))
    images = {"base": BASE_IMAGE, **{
        service: config["services"][service]["image"] for service in BUILD_SERVICES
    }}
    if requested:
        targets = list(dict.fromkeys(requested))
    else:
        missing = set(missing_images(images.values()))
        targets = [service for service, image in images.items() if image in missing]
    if not targets:
        print("所需自建镜像已存在，跳过构建；需要更新源码时指定 build <服务名>")
        return
    if (any(target in targets for target in ("studio", "melotts", "mosstts"))
            and "base" not in targets and not image_exists(BASE_IMAGE)):
        targets.insert(0, "base")
    if (any(target in targets for target in ("base", "kokoro", "qwen"))
            and not image_exists(PYTHON_IMAGE)):
        raise ValueError(f"缺少构建基础镜像 {PYTHON_IMAGE}；"
                         f"请先导入，或显式执行 docker pull {PYTHON_IMAGE}")
    for target in ("melotts", "mosstts"):
        if target in targets and not any((ROOT / "services" / target / "wheels").glob("*.whl")):
            raise ValueError(f"缺少 services/{target}/wheels/ 离线依赖包，请先恢复已有安装包")
    print("构建目标: " + ", ".join(targets), flush=True)
    if "base" in targets:
        run(["docker", "build", "--pull=false", "-t", BASE_IMAGE, "services/studio"])
    services = [target for target in targets if target != "base"]
    if services:
        run(compose() + ["build", "--pull=false", *services])


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="三个本机 TTS 入口：默认仅启动，不构建、不下载"
    )
    parser.add_argument("action", nargs="?", default="start",
                        choices=("a", "start", "check", "build", "status", "logs", "stop"))
    parser.add_argument("services", nargs="*")
    args = parser.parse_args(argv)
    action = "start" if args.action == "a" else args.action
    if args.services and action not in ("build", "logs"):
        parser.error("只有 build 和 logs 接受服务名")
    try:
        if action in ("check", "start", "build"):
            config = configuration()
            if action == "build":
                build(config, args.services)
                return 0
            if not check(config):
                return 1
            if action == "start":
                run(compose() + [
                    "up", "-d", "--no-build", "--pull", "never", "--wait",
                    "--wait-timeout", "300", *ENTRIES,
                ])
                port = config["services"]["studio"]["environment"]["STUDIO_PORT"]
                for value in (port, 29411, 29412):
                    print(f"http://127.0.0.1:{value}/")
        elif action == "status":
            run(compose() + ["ps"])
        elif action == "logs":
            run(compose() + ["logs", "--tail", "100", *args.services])
        elif action == "stop":
            run(compose() + ["stop"])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"Demo 操作失败: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
