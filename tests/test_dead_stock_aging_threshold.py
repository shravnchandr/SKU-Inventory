"""Dead-stock aging tiles start at the dead-stock threshold, so they always
add up to the dead-stock total — whatever Settings says the threshold is."""

import pandas as pd
import pytest

from src.gowri_proj.analysis import _aging_buckets, _dead_stock_aging


def _dead(*days):
    return pd.DataFrame({"days_since_activity": list(days), "value": [1.0] * len(days)})


def test_default_threshold_keeps_the_fixed_buckets():
    assert [b[0] for b in _aging_buckets(90)] == ["90-179", "180-364", "365-729", "730+"]


@pytest.mark.parametrize("threshold", [1, 30, 60, 89, 90, 120, 400, 1000])
def test_tiles_add_up_to_the_dead_stock_total(threshold):
    days = [d for d in (1, 59, 60, 75, 89, 90, 150, 200, 500, 800, 1200) if d >= threshold]
    aging = _dead_stock_aging(_dead(*days), threshold)
    assert sum(b["count"] for b in aging) == len(days)


def test_sixty_day_threshold_adds_a_sixty_to_eighty_nine_tile():
    aging = _dead_stock_aging(_dead(60, 75, 89, 100), 60)
    assert aging[0] == {"bucket": "60-89", "count": 3, "value": 3.0, "min_days": 60, "max_days": 90}
    assert aging[1]["bucket"] == "90-179"


def test_higher_threshold_relabels_the_first_tile():
    assert [b[0] for b in _aging_buckets(120)] == ["120-179", "180-364", "365-729", "730+"]
    assert [b[0] for b in _aging_buckets(1000)] == ["1000+"]
