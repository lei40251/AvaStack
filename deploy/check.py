# 正式部署的启动前检查，输入是 docker compose config 输出的 JSON
# 按实际启用的服务校验模型、密钥、可写目录和本地镜像，发现问题时以非零状态退出
"""根据合并后的 Compose 配置检查交付依赖，供 bin/studio 启动前调用。"""

import json
import os
import subprocess
import sys
from pathlib import Path


def main():
    services = json.load(sys.stdin)["services"]
    application = services["studio"]["environment"]
    required = [Path("models/funasr") / name / "model_quant.onnx"
                for name in ("asr", "online", "vad", "punc")]
    required.append(Path("models/funasr/online/decoder_quant.onnx"))
    melotts = Path("models/vits-melo-tts-zh_en")
    required += [melotts / name for name in (
        "model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "number.fst", "date.fst",
    )]
    if "renderer" in services:
        renderer = services["renderer"]["environment"]
        model = Path(renderer["WAV2LIP_CHECKPOINT"]).name
        face = Path(renderer["WAV2LIP_FACE"]).name
        required += [Path("models/renderer") / model, Path("assets/renderer") / face]
    if "dashscope.aliyuncs.com" in application["LLM_BASE_URL"]:
        required.append(Path("secrets/qwen_api_key"))
    if application.get("TURN_URL"):
        required.append(Path("secrets/turn_secret"))
    if "turn" in services:
        required.append(Path("secrets/turnserver.conf"))
    problems = [f"缺少文件 {path}" for path in required if not path.is_file() or path.stat().st_size == 0]
    if not (melotts / "dict").is_dir():
        problems.append(f"缺少目录 {melotts / 'dict'}")
    for secret_file in ("secrets/qwen_api_key", "secrets/turn_secret"):
        path = Path(secret_file)
        if path in required and path.is_file() and not path.read_text(encoding="utf-8").strip():
            problems.append(f"密钥文件为空 {path}")
    if not Path("state/studio").is_dir() or not os.access("state/studio", os.W_OK):
        problems.append("缺少可写目录 state/studio")
    if "turn" in services:
        turn_config = Path("secrets/turnserver.conf")
        secret = Path("secrets/turn_secret")
        if not application.get("TURN_URL"):
            problems.append("启用 turn 容器时需配置 TURN_URL")
        if turn_config.is_file() and secret.is_file():
            values = [line.partition("=")[2].strip() for line in turn_config.read_text().splitlines()
                      if line.startswith("static-auth-secret=")]
            if values != [secret.read_text().strip()] or not values[0]:
                problems.append("coturn 与 Studio 的共享密钥不一致")
    if "https" in services:
        https = services["https"]["environment"]
        if not https.get("STUDIO_PASSWORD_HASH"):
            problems.append("启用 HTTPS 时需配置 STUDIO_PASSWORD_HASH")
        if application["STUDIO_ORIGIN"] != "https://" + https["STUDIO_HOSTNAME"]:
            problems.append("STUDIO_ORIGIN 必须和 HTTPS 域名一致")
    for image in sorted({service["image"] for service in services.values()}):
        result = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            problems.append(f"缺少已导入镜像 {image}")
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print("部署文件和本地镜像齐全")
    return 0


if __name__ == "__main__":
    sys.exit(main())
