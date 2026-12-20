"""准备 Docker 制作头像所需的本地 S3FD 权重，仅发布校验通过的文件。

功能：准备并校验 Docker 制作头像所需的 S3FD 权重文件（SHA-256）。
上游：renderer/wav2lip_renderer.py；也可命令行单独执行。
下游：Python 标准库。
"""

import argparse  # 标准库 argparse：命令行参数解析
import hashlib  # 标准库 hashlib：哈希摘要
import shutil  # 标准库 shutil：文件操作
import tempfile  # 标准库 tempfile：临时文件/目录
from pathlib import Path  # 标准库 pathlib：文件路径
from urllib.request import urlopen  # 标准库 urllib：HTTP 下载

# 固定模型权重的 SHA256 是文件内容指纹；URL 是离线准备脚本所用的默认下载来源
SHA256 = "619a31681264d3f7f7fc7a16a42cbbe8b23f31a256f75a366e5a1bcd59b33543"
URL = "https://huggingface.co/ByteDance/LatentSync/resolve/main/auxiliary/s3fd-619a316812.pth"


# 先检查是否为文件，再逐块更新哈希避免一次将整个模型读入内存
def verified(path):
    if not path.is_file():
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        # iter(函数, 哨兵) 会重复调用读取函数，返回空 bytes 时自动结束循环
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == SHA256


# 命令行接收权重目录与可选本地源文件；未提供源文件时走默认下载
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("source", type=Path, nargs="?", help="已有的 S3FD 权重，省略则下载")
    args = parser.parse_args()
    target = args.directory / "s3fd.pth"
    if not target.exists():
        args.directory.mkdir(parents=True, exist_ok=True)
        # 在目标目录内暂存下载或复制内容，校验前不发布正式权重文件
        with tempfile.TemporaryDirectory(dir=args.directory) as work:
            temp = Path(work) / target.name
            # 根据是否给定 source 选择本地二进制文件或 HTTP 下载响应，with 负责关闭两端流
            with (args.source.open("rb") if args.source else urlopen(URL, timeout=60)) as src, temp.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            # 只允许哈希完全匹配的文件成为正式权重；硬链接发布已校验文件且不会留下半份目标
            if not verified(temp):
                raise SystemExit("S3FD SHA-256 校验失败，未安装")
            temp.chmod(0o644)
            target.hardlink_to(temp)
    # 已有正式权重也必须验证，不自动覆盖已存在但哈希不匹配的文件
    elif not verified(target):
        raise SystemExit(f"{target} 校验失败，请先备份并移走原文件")
    print(f"S3FD 校验通过，{target}")


if __name__ == "__main__":
    main()
