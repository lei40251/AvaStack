# 轻量 MOSS 运行时的默认输出目录
# 仅提供路径常量，实际目录创建和 WAV 写入由上层运行时负责
from pathlib import Path

DEFAULT_OUTPUT_DIR = Path("/tmp/moss-tts")
