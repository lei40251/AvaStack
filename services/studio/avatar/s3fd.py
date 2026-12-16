"""准备 Docker 制作头像所需的本地 S3FD 权重，仅发布校验通过的文件。"""

import argparse
import hashlib
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

SHA256 = "619a31681264d3f7f7fc7a16a42cbbe8b23f31a256f75a366e5a1bcd59b33543"
URL = "https://huggingface.co/ByteDance/LatentSync/resolve/main/auxiliary/s3fd-619a316812.pth"


def verified(path):
    if not path.is_file():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == SHA256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("source", type=Path, nargs="?", help="已有的 S3FD 权重，省略则下载")
    args = parser.parse_args()
    target = args.directory / "s3fd.pth"
    if not target.exists():
        args.directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.directory) as work:
            temp = Path(work) / target.name
            with (args.source.open("rb") if args.source else urlopen(URL, timeout=60)) as src, temp.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            if not verified(temp):
                raise SystemExit("S3FD SHA-256 校验失败，未安装")
            temp.chmod(0o644)
            target.hardlink_to(temp)
    elif not verified(target):
        raise SystemExit(f"{target} 校验失败，请先备份并移走原文件")
    print(f"S3FD 校验通过，{target}")


if __name__ == "__main__":
    main()
