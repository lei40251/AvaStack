from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_docs_generate_all_markdown_pages(tmp_path: Path) -> None:
    output = tmp_path / "html"
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools/docs_generate.py"), "--output", str(output)],
        check=True,
        capture_output=True,
        text=True,
    )

    markdown_files = sorted((ROOT / "docs").rglob("*.md"))
    html_files = sorted(output.rglob("*.html"))
    assert len(html_files) == len(markdown_files) + 1
    assert f"Generated {len(markdown_files)} Markdown documents" in result.stdout
    assert (output / "index.html").is_file()
    assert (output / "assets" / "styles.css").is_file()
    assert (output / "assets" / "app.js").is_file()
    assert (output / "assets" / "mermaid.min.js").is_file()
    assert (output / "assets" / "mermaid.LICENSE").is_file()
    assert (output / "assets" / "docs-data.js").is_file()

    home = (output / "index.html").read_text(encoding="utf-8")
    home_sidebar = home.split('<aside class="sidebar"', 1)[1].split("</aside>", 1)[0]
    assert '<aside class="sidebar" id="sidebar">' in home
    assert 'class="landing-cards"' in home
    assert 'class="hero"' not in home
    assert "requirements-traceability.html" in home_sidebar
    assert "development-guide.html" in home_sidebar
    assert "HANDOFF.html" not in home
    assert "ADR-001-technology-stack.html" not in home_sidebar


def test_docs_generate_navigation_links_and_mermaid(tmp_path: Path) -> None:
    output = tmp_path / "html"
    subprocess.run(
        [sys.executable, str(ROOT / "tools/docs_generate.py"), "--output", str(output)],
        check=True,
    )

    current_system = (output / "architecture" / "00-current-system.html").read_text(
        encoding="utf-8"
    )
    dev_to_production = (output / "architecture" / "06-dev-to-production.html").read_text(
        encoding="utf-8"
    )
    current_sidebar = current_system.split('<aside class="sidebar"', 1)[1].split(
        "</aside>", 1
    )[0]

    assert 'class="doc-link is-active"' in current_system
    assert '<code class="language-mermaid">' in current_system
    assert 'href="01-private-target.html"' in current_system
    assert 'href="00-current-system.html"' in dev_to_production
    assert 'id="1-当前系统边界"' in current_system
    assert '<aside class="outline">' in current_system
    assert 'id="pageOutline"' in current_system
    assert 'src="../assets/mermaid.min.js"' in current_system
    assert 'class="pager"' in current_system
    assert "上一篇" in current_system
    assert "下一篇" in current_system
    assert "下一页：" not in current_system
    app_script = (output / "assets" / "app.js").read_text(encoding="utf-8")
    assert "diagram-expand-button" in app_script
    assert "setDiagramExpanded" in app_script
    assert "requestFullscreen" not in app_script
    assert "diagram-zoom-controls" in app_script
    assert "setDiagramZoom" in app_script
    assert 'theme: "base"' in app_script
    assert "lightDiagramPalette" in app_script
    assert "darkDiagramPalette" in app_script
    assert "01-private-target.html" in current_sidebar
    assert "ADR-001-technology-stack.html" not in current_sidebar
