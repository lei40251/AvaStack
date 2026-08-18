"""Web 开发控制台的静态契约测试（控制台变更验证入口）。

依据 AGENTS.md：控制台变更需通过 node --check web/app.js 与本测试。
本文件直接检查 web/ 产物（index.html / app.js / styles.css）与
infra/compose/compose.yaml，验证：
- 本地媒体/会话/事件控制能力与浏览器媒体约束（FR-002 / FR-025）；
- 仅绑定回环地址且只读挂载的部署边界；
- 亮色主题文本调色板满足 WCAG AA 对比度回归要求。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).parents[2]


def contrast_ratio(foreground: str, background: str) -> float:
    """按 WCAG 2.x 相对亮度公式计算两种十六进制颜色（#rrggbb）的对比度。

    luminance 计算线性化 RGB 通道后的相对亮度，对比度为
    (L高 + 0.05) / (L低 + 0.05)，供 AA 级别（>= 4.5）断言使用。
    """
    def luminance(value: str) -> float:
        channels = [int(value[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
            for channel in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_web_console_contains_required_local_media_controls() -> None:
    """控制台必须具备的本地媒体与会话控制要素（FR-001/002/022/025）。

    断言 index.html 包含数字人视频、Pipeline 预设、健康状态网格、
    viewer token 与事件导出按钮；app.js 只连本地 Gateway
    （127.0.0.1:8080）、请求回声消除/降噪/自动增益（FR-025）、
    携带 Authorization、使用 TextDecoderStream 解析 SSE 且不依赖
    EventSource 自动重连、提供健康检查接口与主题切换（avastack-theme）。
    """
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    script = (ROOT / "web/app.js").read_text(encoding="utf-8")
    assert "avatarVideo" in html
    assert "pipelinePreset" in html
    assert "http://127.0.0.1:8080" in script
    assert "echoCancellation: true" in script
    assert "noiseSuppression: true" in script
    assert "autoGainControl: true" in script
    assert "Authorization" in script
    assert "TextDecoderStream" in script
    assert "EventSource" not in script
    assert "healthGrid" in html
    assert "/api/v1/dev/health" in script
    assert "viewerTokenButton" in html
    assert "exportEventsButton" in html
    assert "themeToggle" in html
    assert "avastack-theme" in script


def test_compose_serves_web_read_only_on_loopback() -> None:
    """控制台容器只读挂载且仅绑定本机回环地址。

    断言 compose 将 Web 目录以 :ro 只读挂载到 nginx，并把 5173 端口
    仅映射到 127.0.0.1（本地开发控制台不对外暴露）。
    """
    compose = (ROOT / "infra/compose/compose.yaml").read_text(encoding="utf-8")
    assert "127.0.0.1:5173:80" in compose
    assert "../../web:/usr/share/nginx/html:ro" in compose
    assert "read_only: true" in compose


def test_light_theme_text_palette_meets_wcag_aa_contrast() -> None:
    """亮色主题文本调色板的 WCAG AA 对比度回归测试。

    对样式表中固定的前景/背景颜色对逐一断言对比度 >= 4.5（AA 文本
    标准），并确认主按钮规则保持高对比样式——主题改动不得破坏可读性。
    """
    css = (ROOT / "web/styles.css").read_text(encoding="utf-8")
    pairs = [
        ("#15322c", "#edf5f1"),
        ("#48675e", "#ffffff"),
        ("#315b50", "#ffffff"),
        ("#067451", "#ffffff"),
        ("#a32118", "#ffffff"),
        ("#536f67", "#e7efeb"),
    ]
    for foreground, background in pairs:
        assert foreground in css
        assert contrast_ratio(foreground, background) >= 4.5
    primary_rule = (
        'button.primary { color: #fff; border-color: var(--mint); '
        'background: var(--mint); }'
    )
    assert primary_rule in css
