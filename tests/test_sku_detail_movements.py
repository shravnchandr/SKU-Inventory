"""The SKU popup's period table explains itself: free goods, other
receipts, returns/write-offs, and whether the period's numbers add up."""

import pandas as pd

from src.gowri_proj.analysis import sku_history


def _entries(**overrides):
    row = {"report_id": 1, "brand": "B", "sku": "S", "opening_stock": 10.0, "purchase": 5.0,
           "purchase_free": 1.0, "other_receipt": 2.0, "sales": 6.0, "sales_free": 1.0,
           "other_issue": 3.0, "closing_stock": 8.0, "value": 80.0,
           "period_start": pd.Timestamp("2026-06-01"), "period_end": pd.Timestamp("2026-06-30")}  # fmt: skip
    row.update(overrides)
    return pd.DataFrame([row])


def test_history_carries_every_movement_and_the_balance():
    (h,) = sku_history(_entries(), "S")
    assert (h["purchase_free"], h["other_receipt"], h["sales_free"], h["other_issue"]) == (
        1,
        2,
        1,
        3,
    )
    assert h["balance_diff"] == 0  # 10 + 5 + 1 + 2 - 6 - 1 - 3 = 8


def test_unbalanced_period_is_flagged():
    (h,) = sku_history(_entries(closing_stock=13.0), "S")
    assert h["balance_diff"] == -5
