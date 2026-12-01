"""Dead-stock aging tiles carry their day range, so the Dashboard can
narrow the Dead stock list to one tile (checked in Chrome: each tile's
filtered list is exactly its count)."""

from pathlib import Path

import pandas as pd
import pytest

from src.gowri_proj.analysis import _dead_stock_aging

PKG = Path(__file__).parent.parent / "src" / "gowri_proj"


def test_each_bucket_says_its_range():
    dead = pd.DataFrame({"days_since_activity": [95, 200, 400, 800], "value": [1.0] * 4})
    ranges = [(b["min_days"], b["max_days"]) for b in _dead_stock_aging(dead, 90)]
    assert ranges == [(90, 180), (180, 365), (365, 730), (730, None)]


@pytest.mark.parametrize(
    "page", [PKG / "templates" / "dashboard.html", PKG / "dashboard_template.html"]
)
def test_tiles_filter_the_dead_stock_list(page):
    js = page.read_text()
    assert 'data-aging="${i}"' in js and "st.aging" in js
    assert "r.days_since_activity >= lo && (hi === null || r.days_since_activity < hi)" in js
