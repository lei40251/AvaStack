"""洁净室（clean-room）边界契约测试。

这些测试强制执行项目最重要的架构约束：
- TEST-ARC-001：禁止从前身 xavatar 项目导入任何应用代码。
- 规格完整性：docs/architecture/ 下的设计文档必须与 SHA256SUMS 清单中的哈希一致，
  防止设计文档被静默改写从而绕过洁净室边界。
- 可选扩展隔离：外部音频桥接（external-audio bridge）在 M1 里程碑中必须保持缺失。
"""

from __future__ import annotations

import ast
from pathlib import Path

# 仓库根目录（tests/contract 的上两级目录）。
ROOT = Path(__file__).parents[2]

# 前身 xavatar 项目的顶层模块名；一旦被导入即视为违反洁净室边界。
FORBIDDEN_TOP_LEVEL_IMPORTS = {
    "app",
    "avatars",
    "registry",
    "server",
    "streamout",
    "tts",
    "asr",
    "llm",
}


def test_arc_001_no_former_project_imports() -> None:
    """TEST-ARC-001：仓库内任何 Python 文件都不得导入前身项目的顶层模块。"""
    violations: list[str] = []
    for path in ROOT.rglob("*.py"):
        if any(part in {".venv", ".uv-cache", ".local", "generated"} for part in path.parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
            for name in names:
                if name.split(".", 1)[0] in FORBIDDEN_TOP_LEVEL_IMPORTS:
                    violations.append(f"{path.relative_to(ROOT)} imports {name}")
    assert violations == []


def test_specification_integrity_manifest_matches() -> None:
    """验证 docs/architecture/ 下所有设计文档与 SHA256SUMS 清单中的哈希一致。"""
    import hashlib

    manifest_path = ROOT / "docs/architecture/SHA256SUMS"
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        actual = hashlib.sha256((ROOT / "docs/architecture" / relative).read_bytes()).hexdigest()
        assert actual == digest, relative


def test_optional_external_audio_bridge_is_absent() -> None:
    """确保 M1 里程碑中外部音频桥接（external-audio bridge）仍然缺失。"""
    assert not (ROOT / "api/proto/avastack/v1/external_audio.proto").exists()
    assert not (ROOT / "extensions/external_audio_bridge").exists()
