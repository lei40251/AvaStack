"""Build the repository Markdown corpus as a self-contained static documentation site."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit, urlunsplit

import markdown

ROOT = Path(__file__).parents[1]
DOCS_DIR = ROOT / "docs"
DEFAULT_OUTPUT = ROOT / "site" / "docs"
ASSETS_DIR = Path(__file__).with_name("docs_assets")

GROUPS = (
    ("概览", ("development-guide.md", "requirements-traceability.md")),
    ("架构决策记录", ("adr/",)),
    ("架构与规格", ("architecture/",)),
)


@dataclass(frozen=True)
class Document:
    source: Path
    relative: PurePosixPath
    output_relative: PurePosixPath
    title: str
    group: str
    source_text: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="output directory (default: site/docs)",
    )
    return parser.parse_args()


def first_heading(source: str, fallback: str) -> str:
    match = re.search(r"^#\s+(.+?)\s*$", source, flags=re.MULTILINE)
    return match.group(1).strip() if match else fallback


def group_for(relative: PurePosixPath) -> str:
    value = relative.as_posix()
    for label, prefixes in GROUPS:
        if any(value == prefix or value.startswith(prefix) for prefix in prefixes):
            return label
    return "其他"


def discover_documents() -> list[Document]:
    documents = []
    for source in sorted(DOCS_DIR.rglob("*.md")):
        relative = PurePosixPath(source.relative_to(DOCS_DIR).as_posix())
        source_text = source.read_text(encoding="utf-8")
        documents.append(
            Document(
                source=source,
                relative=relative,
                output_relative=relative.with_suffix(".html"),
                title=first_heading(source_text, source.stem),
                group=group_for(relative),
                source_text=source_text,
            )
        )
    return documents


def relative_url(from_page: PurePosixPath, target: PurePosixPath) -> str:
    return os.path.relpath(target.as_posix(), start=from_page.parent.as_posix()).replace(
        os.sep, "/"
    )


def rewrite_markdown_links(rendered: str, document: Document) -> str:
    def replace(match: re.Match[str]) -> str:
        raw_href = html.unescape(match.group(1))
        parts = urlsplit(raw_href)
        if parts.scheme or parts.netloc or not parts.path.lower().endswith(".md"):
            return match.group(0)
        source_target = (document.source.parent / unquote(parts.path)).resolve()
        try:
            target_relative = PurePosixPath(source_target.relative_to(DOCS_DIR.resolve()).as_posix())
        except ValueError:
            return match.group(0)
        if not source_target.is_file():
            return match.group(0)
        target_output = target_relative.with_suffix(".html")
        href = relative_url(document.output_relative, target_output)
        rewritten = urlunsplit(("", "", href, parts.query, parts.fragment))
        return f'href="{html.escape(rewritten, quote=True)}"'

    return re.sub(r'href="([^"]+)"', replace, rendered)


def render_markdown(document: Document) -> tuple[str, list[dict[str, object]]]:
    renderer = markdown.Markdown(
        extensions=["fenced_code", "tables", "toc", "sane_lists"],
        extension_configs={
            "toc": {
                "permalink": True,
                "slugify": unicode_slugify,
                "toc_depth": "2-3",
            }
        },
        output_format="html5",
    )
    source_text = re.sub(r"(?m)^下一页[：:].*(?:\n|$)", "", document.source_text)
    rendered = renderer.convert(source_text)
    return rewrite_markdown_links(rendered, document), renderer.toc_tokens


def render_toc(tokens: list[dict[str, object]]) -> str:
    def walk(items: list[dict[str, object]]) -> str:
        if not items:
            return ""
        links = []
        for item in items:
            children = item.get("children", [])
            nested = walk(children) if isinstance(children, list) else ""
            links.append(
                '<li><a href="#{id}">{name}</a>{nested}</li>'.format(
                    id=html.escape(str(item["id"]), quote=True),
                    name=html.escape(str(item["name"])),
                    nested=nested,
                )
            )
        return f"<ul>{''.join(links)}</ul>"

    return walk(tokens)


def navigation(
    documents: list[Document],
    current: Document | None = None,
    group: str | None = None,
) -> str:
    sections = []
    labels = [label for label, _ in GROUPS] + ["其他"]
    for label in labels:
        if group and label != group:
            continue
        items = [document for document in documents if document.group == label]
        if not items:
            continue
        links = []
        for document in items:
            active = " is-active" if document == current else ""
            href = (
                relative_url(current.output_relative, document.output_relative)
                if current
                else document.output_relative.as_posix()
            )
            links.append(
                f'<li><a class="doc-link{active}" href="{html.escape(href, quote=True)}" '
                f'data-doc-path="{html.escape(document.relative.as_posix(), quote=True)}">'
                f"{html.escape(document.title)}</a></li>"
            )
        sections.append(
            f'<section class="nav-section"><h2>{html.escape(label)}</h2>'
            f'<ul>{"".join(links)}</ul></section>'
        )
    return "".join(sections)


def strip_markdown(source: str) -> str:
    value = re.sub(r"```.*?```", " ", source, flags=re.DOTALL)
    value = re.sub(r"`([^`]*)`", r"\1", value)
    value = re.sub(r"!?\[([^]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"[#>*_|~-]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def unicode_slugify(value: str, separator: str) -> str:
    """Create stable anchors while preserving meaningful Chinese heading text."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    slug = re.sub(r"[^\w]+", separator, normalized, flags=re.UNICODE)
    return slug.strip(separator) or "section"


def page_template(
    document: Document,
    documents: list[Document],
    body: str,
    toc: list[dict[str, object]],
) -> str:
    index = documents.index(document)
    previous = documents[index - 1] if index else None
    following = documents[index + 1] if index + 1 < len(documents) else None
    styles = relative_url(document.output_relative, PurePosixPath("assets/styles.css"))
    script = relative_url(document.output_relative, PurePosixPath("assets/app.js"))
    data = relative_url(document.output_relative, PurePosixPath("assets/docs-data.js"))
    home = relative_url(document.output_relative, PurePosixPath("index.html"))
    home_active = ' class="is-active"' if document.group == "概览" else ""
    architecture_active = ' class="is-active"' if document.group == "架构与规格" else ""
    adr_active = ' class="is-active"' if document.group == "架构决策记录" else ""
    section_count = sum(item.group == document.group for item in documents)
    pager = []
    if previous:
        pager.append(
            f'<a class="pager-card" rel="prev" href="{relative_url(document.output_relative, previous.output_relative)}">'
            f'<span>上一篇</span><strong>← {html.escape(previous.title)}</strong></a>'
        )
    if following:
        pager.append(
            f'<a class="pager-card pager-next" rel="next" href="{relative_url(document.output_relative, following.output_relative)}">'
            f'<span>下一篇</span><strong>{html.escape(following.title)} →</strong></a>'
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="AvaStack 项目文档：{html.escape(document.title, quote=True)}">
  <title>{html.escape(document.title)} · AvaStack Docs</title>
  <link rel="stylesheet" href="{styles}">
</head>
<body data-page="{html.escape(document.relative.as_posix(), quote=True)}">
  <header class="topbar">
    <a class="brand" href="{home}" aria-label="AvaStack 文档首页">
      <span class="brand-mark" aria-hidden="true">A</span>
      <span>AvaStack <b>Docs</b></span>
    </a>
    <nav class="top-tabs" aria-label="文档分区">
      <a{home_active} href="{home}">文档首页</a>
      <a{architecture_active} href="{relative_url(document.output_relative, PurePosixPath('architecture/00-current-system.html'))}">架构</a>
      <a{adr_active} href="{relative_url(document.output_relative, PurePosixPath('adr/ADR-001-technology-stack.html'))}">ADR</a>
    </nav>
    <div class="top-tools">
      <button class="icon-button mobile-menu" id="menuButton" type="button" aria-label="打开文档导航" aria-expanded="false">☰</button>
      <button class="search-button" id="searchButton" type="button"><span>搜索文档</span><kbd>/</kbd></button>
      <button class="icon-button" id="themeButton" type="button" aria-label="切换主题">◐</button>
    </div>
  </header>
  <div class="page-shell">
    <aside class="sidebar" id="sidebar">
      <div class="sidebar-heading">{html.escape(document.group)} <span>{section_count}</span></div>
      <nav aria-label="{html.escape(document.group)}文档">{navigation(documents, document, document.group)}</nav>
    </aside>
    <main class="content">
      <article class="markdown-body">{body}</article>
      <nav class="pager" aria-label="相邻文档">{''.join(pager)}</nav>
      <footer>由仓库内 Markdown 自动生成 · 源文件：<code>docs/{html.escape(document.relative.as_posix())}</code></footer>
    </main>
    <aside class="outline">
      <div class="outline-title">本页内容</div>
      <nav id="pageOutline" aria-label="本页内容">{render_toc(toc)}</nav>
    </aside>
  </div>
  <div class="drawer-backdrop" id="drawerBackdrop"></div>
  <dialog class="search-dialog" id="searchDialog">
    <form method="dialog" class="search-box">
      <div class="search-input-row"><span>⌕</span><input id="searchInput" type="search" placeholder="搜索标题或正文…" autocomplete="off"><button value="cancel" aria-label="关闭">×</button></div>
      <div class="search-results" id="searchResults"></div>
      <div class="search-help"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span><span><kbd>Enter</kbd> 打开</span><span><kbd>Esc</kbd> 关闭</span></div>
    </form>
  </dialog>
  <script src="{data}"></script>
  <script src="{relative_url(document.output_relative, PurePosixPath('assets/mermaid.min.js'))}"></script>
  <script src="{script}"></script>
</body>
</html>
"""


def home_template(documents: list[Document]) -> str:
    cards = []
    descriptions = {
        "概览": "从开发指南、当前里程碑、开发方式与需求追溯开始了解 AvaStack。",
        "架构决策记录": "查阅技术栈、媒体适配、部署与开发环境等已接受决策。",
        "架构与规格": "深入系统边界、服务契约、可靠性、部署配置和验证蓝图。",
    }
    for label, _ in GROUPS:
        items = [document for document in documents if document.group == label]
        first = items[0]
        cards.append(
            f'<a class="landing-card" href="{first.output_relative.as_posix()}">'
            f'<h3>{html.escape(label)}</h3><p>{html.escape(descriptions[label])}</p>'
            f'<span>{len(items)} 篇文档 →</span></a>'
        )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="AvaStack 私有实时数字人平台项目文档">
  <title>AvaStack Docs</title>
  <link rel="stylesheet" href="assets/styles.css">
</head>
<body class="home-page">
  <header class="topbar">
    <a class="brand" href="index.html"><span class="brand-mark">A</span><span>AvaStack <b>Docs</b></span></a>
    <nav class="top-tabs"><a class="is-active" href="index.html">文档首页</a><a href="architecture/00-current-system.html">架构</a><a href="adr/ADR-001-technology-stack.html">ADR</a></nav>
    <div class="top-tools"><button class="icon-button mobile-menu" id="menuButton" type="button" aria-label="打开文档导航" aria-expanded="false">☰</button><button class="search-button" id="searchButton" type="button"><span>搜索文档</span><kbd>/</kbd></button><button class="icon-button" id="themeButton" type="button" aria-label="切换主题">◐</button></div>
  </header>
  <div class="page-shell">
    <aside class="sidebar" id="sidebar"><div class="sidebar-heading">概览 <span>2</span></div><nav aria-label="概览文档">{navigation(documents, group="概览")}</nav></aside>
    <main class="content landing-content">
      <article class="markdown-body landing-article">
        <h1>AvaStack</h1>
        <h2>私有实时数字人平台文档</h2>
        <p class="landing-lead">这里集中记录 AvaStack 的当前实现、目标架构、服务契约、架构决策、验证计划与开发维护信息。</p>
        <blockquote><strong>文档原则：</strong>站点直接由仓库中的 {len(documents)} 份 Markdown 构建，源文档始终是唯一事实来源；架构文档与 ADR 的约束优先于生成页面。</blockquote>
        <div class="landing-cards">{''.join(cards)}</div>
        <h2>推荐阅读顺序</h2>
        <div class="landing-links">
          <a class="landing-link-item" href="development-guide.html"><strong>开发指南</strong><span>当前里程碑、已实现系统、开发流程与已知限制</span></a>
          <a class="landing-link-item" href="architecture/00-current-system.html"><strong>当前系统</strong><span>从系统边界、模型调用链和媒体流开始理解实现</span></a>
          <a class="landing-link-item" href="architecture/01-private-target.html"><strong>目标架构</strong><span>私有化服务拆分、所有权与运行边界</span></a>
          <a class="landing-link-item" href="requirements-traceability.html"><strong>需求追溯</strong><span>需求、实现、测试和证据之间的映射</span></a>
        </div>
        <section class="landing-status">
          <h2>当前里程碑</h2>
          <ul><li><strong>M0</strong>：契约冻结与生成式 API 基线已完成。</li><li><strong>M1</strong>：Windows + WSL2 无 GPU mock 平台已完成并验证。</li><li><strong>M2–M4</strong>：等待模型、硬件、许可证与生产部署决策。</li></ul>
        </section>
      </article>
      <footer>由仓库内 Markdown 自动生成 · AvaStack Documentation</footer>
    </main>
  </div>
  <div class="drawer-backdrop" id="drawerBackdrop"></div>
  <dialog class="search-dialog" id="searchDialog"><form method="dialog" class="search-box"><div class="search-input-row"><span>⌕</span><input id="searchInput" type="search" placeholder="搜索标题或正文…" autocomplete="off"><button value="cancel" aria-label="关闭">×</button></div><div class="search-results" id="searchResults"></div><div class="search-help"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span><span><kbd>Enter</kbd> 打开</span><span><kbd>Esc</kbd> 关闭</span></div></form></dialog>
  <script src="assets/docs-data.js"></script><script src="assets/mermaid.min.js"></script><script src="assets/app.js"></script>
</body></html>
"""


def build(output: Path) -> int:
    documents = discover_documents()
    if not documents:
        raise RuntimeError(f"no Markdown documents found under {DOCS_DIR}")

    output = output.resolve()
    if output == DOCS_DIR.resolve() or DOCS_DIR.resolve() in output.parents:
        raise ValueError("output must be outside docs/ to avoid recursively ingesting generated pages")

    if output.exists():
        shutil.rmtree(output)
    (output / "assets").mkdir(parents=True)
    shutil.copy2(ASSETS_DIR / "styles.css", output / "assets" / "styles.css")
    shutil.copy2(ASSETS_DIR / "app.js", output / "assets" / "app.js")
    shutil.copy2(ASSETS_DIR / "mermaid.min.js", output / "assets" / "mermaid.min.js")
    shutil.copy2(ASSETS_DIR / "mermaid.LICENSE", output / "assets" / "mermaid.LICENSE")

    search_data = []
    for document in documents:
        body, toc = render_markdown(document)
        target = output / Path(document.output_relative.as_posix())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page_template(document, documents, body, toc), encoding="utf-8")
        search_data.append(
            {
                "title": document.title,
                "group": document.group,
                "path": document.output_relative.as_posix(),
                "source": document.relative.as_posix(),
                "text": strip_markdown(document.source_text),
            }
        )

    (output / "index.html").write_text(home_template(documents), encoding="utf-8")
    payload = json.dumps(search_data, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )
    (output / "assets" / "docs-data.js").write_text(
        f"window.AVASTACK_DOCS={payload};\n", encoding="utf-8"
    )
    return len(documents)


def main() -> None:
    args = parse_args()
    count = build(args.output)
    print(f"Generated {count} Markdown documents at {args.output.resolve()}")


if __name__ == "__main__":
    main()
