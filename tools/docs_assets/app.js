const root = document.documentElement;
const preferredTheme = localStorage.getItem("avastack-docs-theme");
const systemDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
root.dataset.theme = preferredTheme || (systemDark ? "dark" : "light");

const themeButton = document.querySelector("#themeButton");
themeButton?.addEventListener("click", () => {
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("avastack-docs-theme", root.dataset.theme);
  document.dispatchEvent(new CustomEvent("avastack-theme-change"));
});

const sidebar = document.querySelector("#sidebar");
const backdrop = document.querySelector("#drawerBackdrop");
const menuButton = document.querySelector("#menuButton");
const setMenu = (open) => {
  sidebar?.classList.toggle("is-open", open);
  backdrop?.classList.toggle("is-open", open);
  menuButton?.setAttribute("aria-expanded", String(open));
};
menuButton?.addEventListener("click", () => setMenu(!sidebar?.classList.contains("is-open")));
backdrop?.addEventListener("click", () => setMenu(false));

document.querySelectorAll(".markdown-body table").forEach((table) => {
  const wrapper = document.createElement("div");
  wrapper.className = "table-wrap";
  table.before(wrapper);
  wrapper.append(table);
});

document.querySelectorAll(".markdown-body pre").forEach((pre) => {
  const code = pre.querySelector("code");
  if (!code || code.classList.contains("language-mermaid")) return;
  const button = document.createElement("button");
  button.className = "copy-button";
  button.type = "button";
  button.textContent = "复制";
  button.addEventListener("click", async () => {
    await navigator.clipboard.writeText(code.textContent || "");
    button.textContent = "已复制";
    window.setTimeout(() => { button.textContent = "复制"; }, 1200);
  });
  pre.append(button);
});

async function renderDiagrams() {
  const mermaidBlocks = [...document.querySelectorAll("code.language-mermaid")];
  if (!mermaidBlocks.length) return;
  mermaidBlocks.forEach((code, index) => {
    const wrapper = document.createElement("div");
    wrapper.className = "mermaid-wrap";
    const toolbar = document.createElement("div");
    toolbar.className = "diagram-toolbar";
    const zoomControls = document.createElement("div");
    zoomControls.className = "diagram-zoom-controls";
    const zoomOutButton = diagramToolButton("−", "缩小流程图");
    const zoomValue = document.createElement("span");
    zoomValue.className = "diagram-zoom-value";
    zoomValue.textContent = "100%";
    const zoomInButton = diagramToolButton("＋", "放大流程图");
    const zoomResetButton = diagramToolButton("重置", "重置流程图缩放");
    zoomResetButton.classList.add("diagram-zoom-reset");
    zoomControls.append(zoomOutButton, zoomValue, zoomInButton, zoomResetButton);
    const expandButton = document.createElement("button");
    expandButton.className = "diagram-expand-button";
    expandButton.type = "button";
    expandButton.setAttribute("aria-label", "展开查看流程图");
    expandButton.textContent = "⛶ 展开查看";
    toolbar.append(zoomControls, expandButton);
    const diagram = document.createElement("div");
    diagram.className = "mermaid";
    diagram.id = `mermaid-${index}`;
    diagram.textContent = code.textContent;
    diagram.dataset.source = code.textContent;
    wrapper.dataset.zoom = "1";
    wrapper.append(toolbar, diagram);
    expandButton.addEventListener("click", () => {
      setDiagramExpanded(wrapper, !wrapper.classList.contains("is-expanded"));
    });
    zoomOutButton.addEventListener("click", () => changeDiagramZoom(wrapper, -0.25));
    zoomInButton.addEventListener("click", () => changeDiagramZoom(wrapper, 0.25));
    zoomResetButton.addEventListener("click", () => setDiagramZoom(wrapper, 1));
    diagram.addEventListener("wheel", (event) => {
      if (!wrapper.classList.contains("is-expanded") || !event.ctrlKey) return;
      event.preventDefault();
      changeDiagramZoom(wrapper, event.deltaY < 0 ? 0.25 : -0.25);
    }, { passive: false });
    code.parentElement.replaceWith(wrapper);
  });
  try {
    const mermaid = window.mermaid;
    if (!mermaid) throw new Error("Mermaid runtime is unavailable");
    const renderMermaid = async () => {
      document.querySelectorAll(".mermaid").forEach((node) => {
        node.removeAttribute("data-processed");
        node.textContent = node.dataset.source || node.textContent;
      });
      mermaid.initialize(mermaidTheme());
      await mermaid.run({ querySelector: ".mermaid" });
    };
    await renderMermaid();
    document.addEventListener("avastack-theme-change", () => {
      renderMermaid().catch(() => {});
    });
  } catch {
    document.querySelectorAll(".mermaid").forEach((node) => {
      const source = document.createElement("pre");
      source.className = "mermaid-source";
      const code = document.createElement("code");
      code.textContent = node.textContent;
      source.append(code);
      node.replaceWith(source);
    });
  }
}
renderDiagrams();

function diagramToolButton(label, ariaLabel) {
  const button = document.createElement("button");
  button.className = "diagram-zoom-button";
  button.type = "button";
  button.textContent = label;
  button.setAttribute("aria-label", ariaLabel);
  return button;
}

function mermaidTheme() {
  const dark = root.dataset.theme === "dark";
  return {
    startOnLoad: false,
    securityLevel: "strict",
    theme: "base",
    darkMode: dark,
    fontFamily: 'Inter, "PingFang SC", "Microsoft YaHei", sans-serif',
    flowchart: {
      curve: "basis",
      htmlLabels: true,
      nodeSpacing: 44,
      rankSpacing: 56,
      padding: 18,
      useMaxWidth: true,
    },
    sequence: {
      actorFontSize: 15,
      actorMargin: 64,
      diagramMarginX: 24,
      diagramMarginY: 20,
      messageFontSize: 14,
      noteFontSize: 14,
      useMaxWidth: true,
    },
    themeVariables: dark ? darkDiagramPalette() : lightDiagramPalette(),
  };
}

function lightDiagramPalette() {
  return {
    darkMode: false,
    background: "#ffffff",
    primaryColor: "#eaf6ff",
    primaryTextColor: "#1f2937",
    primaryBorderColor: "#168bce",
    secondaryColor: "#f1f5f9",
    secondaryTextColor: "#334155",
    secondaryBorderColor: "#94a3b8",
    tertiaryColor: "#f8fafc",
    tertiaryTextColor: "#334155",
    tertiaryBorderColor: "#cbd5e1",
    lineColor: "#64748b",
    textColor: "#1f2937",
    mainBkg: "#eaf6ff",
    nodeBorder: "#168bce",
    clusterBkg: "#f8fafc",
    clusterBorder: "#cbd5e1",
    edgeLabelBackground: "#ffffff",
    actorBkg: "#eaf6ff",
    actorBorder: "#168bce",
    actorTextColor: "#1f2937",
    actorLineColor: "#94a3b8",
    signalColor: "#475569",
    signalTextColor: "#1f2937",
    labelBoxBkgColor: "#f8fafc",
    labelBoxBorderColor: "#94a3b8",
    labelTextColor: "#334155",
    loopTextColor: "#334155",
    noteBkgColor: "#fff7d6",
    noteBorderColor: "#d6a600",
    noteTextColor: "#594a00",
    activationBkgColor: "#dceeff",
    activationBorderColor: "#168bce",
    sequenceNumberColor: "#ffffff",
  };
}

function darkDiagramPalette() {
  return {
    darkMode: true,
    background: "#111725",
    primaryColor: "#16304a",
    primaryTextColor: "#e7f3ff",
    primaryBorderColor: "#45b7f3",
    secondaryColor: "#1e293b",
    secondaryTextColor: "#dbeafe",
    secondaryBorderColor: "#64748b",
    tertiaryColor: "#131d2b",
    tertiaryTextColor: "#d7e1ef",
    tertiaryBorderColor: "#475569",
    lineColor: "#94a3b8",
    textColor: "#e7edf6",
    mainBkg: "#16304a",
    nodeBorder: "#45b7f3",
    clusterBkg: "#131d2b",
    clusterBorder: "#475569",
    edgeLabelBackground: "#111725",
    actorBkg: "#16304a",
    actorBorder: "#45b7f3",
    actorTextColor: "#e7f3ff",
    actorLineColor: "#64748b",
    signalColor: "#cbd5e1",
    signalTextColor: "#e7edf6",
    labelBoxBkgColor: "#1e293b",
    labelBoxBorderColor: "#64748b",
    labelTextColor: "#e2e8f0",
    loopTextColor: "#e2e8f0",
    noteBkgColor: "#3d351c",
    noteBorderColor: "#d5ae38",
    noteTextColor: "#fff1ad",
    activationBkgColor: "#24496a",
    activationBorderColor: "#45b7f3",
    sequenceNumberColor: "#0f172a",
  };
}

function setDiagramExpanded(wrapper, expanded) {
  document.querySelectorAll(".mermaid-wrap.is-expanded").forEach((item) => {
    item.classList.remove("is-expanded");
  });
  wrapper.classList.toggle("is-expanded", expanded);
  document.body.classList.toggle("diagram-expanded", expanded);
  updateDiagramButtons();
}

function changeDiagramZoom(wrapper, delta) {
  setDiagramZoom(wrapper, Number(wrapper.dataset.zoom || 1) + delta);
}

function setDiagramZoom(wrapper, requestedZoom) {
  const zoom = Math.min(4, Math.max(0.5, requestedZoom));
  wrapper.dataset.zoom = String(zoom);
  wrapper.style.setProperty("--diagram-zoom-width", `${zoom * 100}%`);
  const value = wrapper.querySelector(".diagram-zoom-value");
  if (value) value.textContent = `${Math.round(zoom * 100)}%`;
}

function updateDiagramButtons() {
  document.querySelectorAll(".mermaid-wrap").forEach((wrapper) => {
    const expanded = wrapper.classList.contains("is-expanded");
    const button = wrapper.querySelector(".diagram-expand-button");
    if (!button) return;
    button.textContent = expanded ? "× 收起" : "⛶ 展开查看";
    button.setAttribute("aria-label", expanded ? "收起流程图" : "展开查看流程图");
  });
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const expanded = document.querySelector(".mermaid-wrap.is-expanded");
  if (expanded) setDiagramExpanded(expanded, false);
});

const outlineLinks = [...document.querySelectorAll("#pageOutline a")];
const observedHeadings = outlineLinks
  .map((link) => document.getElementById(decodeURIComponent(link.hash.slice(1))))
  .filter(Boolean);
if (observedHeadings.length) {
  const observer = new IntersectionObserver((entries) => {
    const visible = entries.filter((entry) => entry.isIntersecting).at(-1);
    if (!visible) return;
    outlineLinks.forEach((link) => link.classList.toggle("is-active", link.hash === `#${visible.target.id}`));
  }, { rootMargin: "-80px 0px -72%", threshold: 0 });
  observedHeadings.forEach((heading) => observer.observe(heading));
}

const dialog = document.querySelector("#searchDialog");
const searchButton = document.querySelector("#searchButton");
const input = document.querySelector("#searchInput");
const results = document.querySelector("#searchResults");
const docs = window.AVASTACK_DOCS || [];
let selectedIndex = 0;

const pageDepth = document.body.dataset.page?.split("/").length - 1 || 0;
const basePrefix = document.body.classList.contains("home-page") ? "" : "../".repeat(pageDepth);
const escapeHtml = (value) => value.replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]);

function rank(documentInfo, query) {
  const title = documentInfo.title.toLocaleLowerCase();
  const source = documentInfo.source.toLocaleLowerCase();
  const text = documentInfo.text.toLocaleLowerCase();
  if (title === query) return 100;
  if (title.startsWith(query)) return 70;
  if (title.includes(query)) return 50;
  if (source.includes(query)) return 30;
  if (text.includes(query)) return 10;
  return 0;
}

function renderResults() {
  const query = input.value.trim().toLocaleLowerCase();
  const matches = (query ? docs.map((doc) => ({ doc, score: rank(doc, query) })).filter((item) => item.score).sort((a, b) => b.score - a.score) : docs.map((doc) => ({ doc, score: 1 }))).slice(0, 12);
  selectedIndex = Math.min(selectedIndex, Math.max(0, matches.length - 1));
  if (!matches.length) {
    results.innerHTML = '<div class="search-empty">没有找到匹配文档</div>';
    return;
  }
  results.innerHTML = matches.map(({ doc }, index) => `<a class="search-result${index === selectedIndex ? " is-selected" : ""}" href="${basePrefix}${encodeURI(doc.path)}"><strong>${escapeHtml(doc.title)}</strong><span>${escapeHtml(doc.group)} · docs/${escapeHtml(doc.source)}</span></a>`).join("");
}

function openSearch() {
  if (!dialog?.open) dialog?.showModal();
  selectedIndex = 0;
  renderResults();
  window.setTimeout(() => input?.focus(), 0);
}
searchButton?.addEventListener("click", openSearch);
input?.addEventListener("input", () => { selectedIndex = 0; renderResults(); });
document.addEventListener("keydown", (event) => {
  if (event.key === "/" && !dialog?.open && !["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) {
    event.preventDefault();
    openSearch();
  }
  if (!dialog?.open || !["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) return;
  const links = [...results.querySelectorAll(".search-result")];
  if (!links.length) return;
  event.preventDefault();
  if (event.key === "ArrowDown") selectedIndex = (selectedIndex + 1) % links.length;
  if (event.key === "ArrowUp") selectedIndex = (selectedIndex - 1 + links.length) % links.length;
  if (event.key === "Enter") { links[selectedIndex].click(); return; }
  links.forEach((link, index) => link.classList.toggle("is-selected", index === selectedIndex));
  links[selectedIndex].scrollIntoView({ block: "nearest" });
});
