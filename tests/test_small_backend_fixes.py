"""CSV carriage returns, the CLI's --open link, and period tie-breaks."""

import csv
import io
import sys
from datetime import date

import pandas as pd

from src.gowri_proj import analysis, db
from src.gowri_proj.parser import ReportMeta
from src.gowri_proj.web_helpers import csv_cell


def test_carriage_return_is_quoted():
    assert csv_cell("a\rb") == '"a\rb"'
    row = list(csv.reader(io.StringIO(",".join([csv_cell("a\rb"), csv_cell("c")]))))
    assert row == [["a\rb", "c"]]


def test_open_link_is_a_proper_file_uri(tmp_path, monkeypatch):
    import main

    meta = ReportMeta("T", "C", date(2026, 6, 1), date(2026, 6, 30))
    row = {"brand": "B", "sku": "S", "opening_stock": 5.0, "purchase": 0.0, "purchase_free": 0.0,
           "other_receipt": 0.0, "sales": 1.0, "sales_free": 0.0, "other_issue": 0.0,
           "closing_stock": 4.0, "value": 4.0}  # fmt: skip
    with db.connect(str(tmp_path / "t.db")) as conn:
        db.import_report(conn, pd.DataFrame([row]), meta, "jun.xls")
    opened = []
    monkeypatch.setattr(main.webbrowser, "open", opened.append)
    out = tmp_path / "Gowri Projects" / "out.html"
    monkeypatch.setattr(
        sys, "argv",
        ["main.py", "--db", str(tmp_path / "t.db"), "dashboard", "--out", str(out), "--open"],
    )  # fmt: skip
    main.main()
    assert opened == [out.resolve().as_uri()]
    assert "%20" in opened[0] and " " not in opened[0]


def _entries():
    # Two reports sharing a period_end (a wide baseline and a monthly one),
    # listed in the "wrong" order on purpose.
    base = {"brand": "B", "sku": "S", "purchase": 0.0, "purchase_free": 0.0, "other_receipt": 0.0,
            "sales": 1.0, "sales_free": 0.0, "other_issue": 0.0, "value": 1.0,
            "company": "T", "location": "T"}  # fmt: skip
    return pd.DataFrame(
        [
            {**base, "report_id": 2, "opening_stock": 7.0, "closing_stock": 6.0,
             "period_start": pd.Timestamp("2026-06-01"), "period_end": pd.Timestamp("2026-06-30")},
            {**base, "report_id": 1, "opening_stock": 9.0, "closing_stock": 6.0,
             "period_start": pd.Timestamp("2026-01-01"), "period_end": pd.Timestamp("2026-06-30")},
        ]
    )  # fmt: skip


def test_sku_history_orders_equal_period_ends_by_start():
    hist = analysis.sku_history(_entries(), "S")
    assert [h["opening_stock"] for h in hist] == [9.0, 7.0]
