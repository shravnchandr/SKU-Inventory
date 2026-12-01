"""Low stock is listed most urgent first: fewest days of cover at the top.

It used to be sorted descending, like the value-ranked lists, so the
"Download all lists (Excel)" workbook and `main.py --excel` put the item
with hours of stock left at the very bottom.
"""

import io
from datetime import date

import pandas as pd
from openpyxl import load_workbook

from src.gowri_proj import analysis, db
from src.gowri_proj.parser import ReportMeta
from src.gowri_proj.webapp import create_app


def _row(sku, closing):
    # 30 sold over a 30-day report: 1 a day, so days of cover == closing.
    return {
        "brand": "B", "sku": sku, "opening_stock": closing + 30, "purchase": 0.0,
        "purchase_free": 0.0, "other_receipt": 0.0, "sales": 30.0, "sales_free": 0.0,
        "other_issue": 0.0, "closing_stock": float(closing), "value": float(closing),
    }  # fmt: skip


def _load(db_path):
    meta = ReportMeta("T", "C", date(2026, 6, 1), date(2026, 6, 30))
    df = pd.DataFrame([_row("TEN", 10), _row("TWO", 2), _row("FIVE", 5)])
    with db.connect(db_path) as conn:
        db.import_report(conn, df, meta, "jun.xls")
        return db.load_all_entries(conn)


def test_summary_low_stock_most_urgent_first(tmp_path):
    summary = analysis.summarize_history(_load(str(tmp_path / "t.db")))
    assert list(summary.low_stock["sku"]) == ["TWO", "FIVE", "TEN"]


def test_excel_low_stock_sheet_most_urgent_first(tmp_path):
    path = str(tmp_path / "t.db")
    _load(path)
    app = create_app(db_path=path, uploads_dir=str(tmp_path / "u"))
    wb = load_workbook(io.BytesIO(app.test_client().get("/api/action-lists/export.xlsx").data))
    ws = wb["Low Stock"]
    header = [c.value for c in ws[1]]
    sku_col = header.index("SKU")
    assert [r[sku_col] for r in ws.iter_rows(min_row=2, values_only=True)] == ["TWO", "FIVE", "TEN"]
