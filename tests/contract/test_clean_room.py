from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).parents[2]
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
    import hashlib

    manifest_path = ROOT / "docs/specification/SHA256SUMS"
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        actual = hashlib.sha256((ROOT / "docs/specification" / relative).read_bytes()).hexdigest()
        assert actual == digest, relative


def test_optional_external_audio_bridge_is_absent() -> None:
    assert not (ROOT / "api/proto/xavatar/v1/external_audio.proto").exists()
    assert not (ROOT / "extensions/external_audio_bridge").exists()
