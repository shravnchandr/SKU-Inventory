"""'Your move' counts open their own list on the Dashboard (and in the
standalone file). Checked in Chrome when written."""

from pathlib import Path

import pytest

PKG = Path(__file__).parent.parent / "src" / "gowri_proj"


@pytest.mark.parametrize(
    "page", [PKG / "templates" / "dashboard.html", PKG / "dashboard_template.html"]
)
def test_counts_link_to_their_tab(page):
    js = page.read_text()
    assert "goTab('out_of_stock'" in js and "goTab('low_stock'" in js
    assert "selectTab(a.dataset.goTab)" in js
