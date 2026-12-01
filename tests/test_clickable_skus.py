"""SKUs listed on Reports and Review open their history — including a name
as it appeared in a file that has since been joined up under a newer one."""

from datetime import date
from pathlib import Path

import pandas as pd

from src.gowri_proj import db
from src.gowri_proj.parser import ReportMeta
from src.gowri_proj.webapp import create_app

T = Path(__file__).parent.parent / "src" / "gowri_proj" / "templates"


def _row(sku, opening, closing):
    return {"brand": "BRAND", "sku": sku, "opening_stock": opening, "purchase": 0.0,
            "purchase_free": 0.0, "other_receipt": 0.0, "sales": 0.0, "sales_free": 0.0,
            "other_issue": 0.0, "closing_stock": closing, "value": closing * 10}  # fmt: skip


def test_old_name_opens_the_item_it_now_belongs_to(tmp_path):
    path = str(tmp_path / "t.db")
    with db.connect(path) as conn:
        # Same name once the pharmacy's "(NON)" tag is removed: joined up.
        db.import_report(
            conn,
            pd.DataFrame([_row("AMLOKIND 5MG TAB", 5, 5)]),
            ReportMeta("T", "C", date(2026, 5, 1), date(2026, 5, 31)),
            "may.xls",
        )
        db.import_report(conn, pd.DataFrame([_row("AMLOKIND 5MG TAB (NON)", 5, 5)]),
                         ReportMeta("T", "C", date(2026, 6, 1), date(2026, 6, 30)), "jun.xls")  # fmt: skip
    c = create_app(db_path=path, uploads_dir=str(tmp_path / "u")).test_client()
    old = c.get("/api/sku-detail?sku=AMLOKIND%205MG%20TAB").get_json()
    new = c.get("/api/sku-detail?sku=AMLOKIND%205MG%20TAB%20%28NON%29").get_json()
    assert len(old["history"]) == len(new["history"]) == 2
    assert old["aliases"] == new["aliases"] and old["aliases"]


def test_reports_tables_and_review_names_are_clickable():
    reports = (T / "reports.html").read_text()
    assert reports.count('class="row-clickable" data-brand=') == 3  # churn, quality, unmatched
    assert reports.count("makeRowsClickable(") == 3
    review = (T / "review.html").read_text()
    assert review.count("nameLink(r.old_name") == 3 and review.count("nameLink(r.new_name") == 3


def test_sku_popup_brand_opens_the_brand():
    assert "data-open-brand=" in (T / "base.html").read_text()


def test_popup_names_the_item_it_resolved_to_and_its_brand(tmp_path):
    # An old name resolves to the item it's joined under — the response's
    # sku is that name (the popup's title), and an item no longer stocked
    # still gets its brand when the caller passed none.
    path = str(tmp_path / "t.db")
    with db.connect(path) as conn:
        db.import_report(
            conn,
            pd.DataFrame([_row("AMLOKIND 5MG TAB", 5, 5), _row("GONE TAB", 3, 0)]),
            ReportMeta("T", "C", date(2026, 5, 1), date(2026, 5, 31)),
            "may.xls",
        )
        db.import_report(conn, pd.DataFrame([_row("AMLOKIND 5MG TAB (NON)", 5, 5)]),
                         ReportMeta("T", "C", date(2026, 6, 1), date(2026, 6, 30)), "jun.xls")  # fmt: skip
    c = create_app(db_path=path, uploads_dir=str(tmp_path / "u")).test_client()
    old = c.get("/api/sku-detail?sku=AMLOKIND%205MG%20TAB").get_json()
    assert old["sku"] != "AMLOKIND 5MG TAB" and "AMLOKIND 5MG TAB" in old["aliases"]
    gone = c.get("/api/sku-detail?sku=GONE%20TAB").get_json()
    assert gone["current"] is None and gone["brand"] == "BRAND"


def test_popup_title_uses_the_resolved_name():
    assert (
        '<div class="detail-title">${escapeHtml(data.sku || sku)}' in (T / "base.html").read_text()
    )
