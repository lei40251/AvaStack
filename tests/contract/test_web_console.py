from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).parents[2]


def contrast_ratio(foreground: str, background: str) -> float:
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
    assert "xavatar-theme" in script


def test_compose_serves_web_read_only_on_loopback() -> None:
    compose = (ROOT / "infra/compose/compose.yaml").read_text(encoding="utf-8")
    assert "127.0.0.1:5173:80" in compose
    assert "../../web:/usr/share/nginx/html:ro" in compose
    assert "read_only: true" in compose


def test_light_theme_text_palette_meets_wcag_aa_contrast() -> None:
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
