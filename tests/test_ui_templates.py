"""Guards for front-end fixes that live in templates (checked in a real
browser when they were made; these keep them from quietly coming undone)."""

import re
from pathlib import Path

import pytest

PKG = Path(__file__).parent.parent / "src" / "gowri_proj"
PAGES = sorted((PKG / "templates").glob("*.html")) + [PKG / "dashboard_template.html"]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_colours_are_css_variables_not_resolved_values(page):
    # A colour resolved once with getComputedStyle is baked in as hex and
    # stays in the old palette after the light/dark toggle; var(--x)
    # follows it.
    assert "getPropertyValue" not in page.read_text()


@pytest.mark.parametrize("page", ["templates/base.html", "dashboard_template.html"])
def test_every_theme_block_defines_status_neutral(page):
    css = (PKG / page).read_text()
    blocks = re.findall(r"(:root[^{]*)\{([^}]*)\}", css)
    themed = [body for sel, body in blocks if "--status-critical" in body]
    assert len(themed) == 3  # light, dark-by-OS, dark-by-toggle
    assert all("--status-neutral" in body for body in themed)


@pytest.mark.parametrize("page", ["templates/dashboard.html", "dashboard_template.html"])
def test_table_sort_handles_missing_values_before_comparing_text(page):
    js = (PKG / page).read_text()
    assert "? Infinity : -Infinity" not in js
    assert "if (aMissing || bMissing)" in js


def test_global_search_ignores_stale_responses():
    js = (PKG / "templates" / "base.html").read_text()
    assert js.count("if (seq !== searchSeq) return;") == 2


def test_review_filter_box_is_not_rebuilt_per_keystroke():
    js = (PKG / "templates" / "review.html").read_text()
    assert "if (!filterEl) {" in js and "again.focus()" not in js


def test_standalone_theme_toggle_starts_from_the_os_setting():
    js = (PKG / "dashboard_template.html").read_text()
    assert "prefers-color-scheme: dark)').matches" in js
