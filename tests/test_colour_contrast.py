"""Every text/background colour pairing in the themes meets WCAG AA
(4.5:1), in light mode and both dark-mode blocks. The status colours are
fills; text on or in them uses the --on-status-* / --status-*-text tokens.
Rendered pages were checked in Chrome when these were set (0 failures on
every page, both themes); this keeps the tokens from drifting back."""

import re
from pathlib import Path

import pytest

BASE = Path(__file__).parent.parent / "src" / "gowri_proj" / "templates" / "base.html"
STANDALONE = Path(__file__).parent.parent / "src" / "gowri_proj" / "dashboard_template.html"


def _lum(hex_colour):
    h = hex_colour.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    rgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def _ratio(a, b):
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _theme_blocks(path):
    css = path.read_text()
    blocks = [
        body for _, body in re.findall(r"(:root[^{]*)\{([^}]*)\}", css) if "--surface-1" in body
    ]
    assert len(blocks) == 3  # light, dark by OS setting, dark by toggle
    return [dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{3,6})\b", b)) for b in blocks]


PAIRS = [
    ("--text-primary", "--surface-1"),
    ("--text-secondary", "--surface-2"),
    ("--text-muted", "--surface-1"),
    ("--text-muted", "--surface-2"),
    ("--accent-text", "--surface-1"),
    ("--on-accent", "--accent"),
    ("--on-accent", "--accent-hover"),
    ("--on-accent", "--accent-active"),
    ("--status-good-text", "--surface-1"),
    ("--status-warning-text", "--surface-1"),
    ("--status-warning-text", "--surface-2"),
    ("--status-critical-text", "--surface-1"),
    ("--on-status-good", "--status-good"),
    ("--on-status-warning", "--status-warning"),
    ("--on-status-serious", "--status-serious"),
    ("--on-status-critical", "--status-critical"),
    ("--on-status-neutral", "--status-neutral"),
    ("--on-status-overstock", "--status-overstock-badge"),
]


@pytest.mark.parametrize("theme", [0, 1, 2], ids=["light", "dark-os", "dark-toggle"])
@pytest.mark.parametrize("fg, bg", PAIRS, ids=[f"{f} on {b}" for f, b in PAIRS])
def test_web_app_pairs_meet_aa(theme, fg, bg):
    tokens = _theme_blocks(BASE)[theme]
    assert _ratio(tokens[fg], tokens[bg]) >= 4.5


@pytest.mark.parametrize("theme", [0, 1, 2], ids=["light", "dark-os", "dark-toggle"])
@pytest.mark.parametrize("fg, bg", [("--text-muted", "--surface-1"), ("--text-muted", "--surface-2"),
                                    ("--accent-text", "--surface-1"), ("--status-critical-text", "--surface-1")])  # fmt: skip
def test_standalone_dashboard_pairs_meet_aa(theme, fg, bg):
    tokens = _theme_blocks(STANDALONE)[theme]
    assert _ratio(tokens[fg], tokens[bg]) >= 4.5


def test_no_white_text_hardcoded_on_status_fills():
    for path in [BASE, *BASE.parent.glob("*.html"), STANDALONE]:
        text = path.read_text()
        assert 'status-badge" style="background:var(--status-serious)">' not in text
        assert "⭳" not in text  # missing from some Windows fonts; ↓ is everywhere
