"""Spreadsheet-supplied text is escaped before it goes into HTML."""

from datetime import date
from pathlib import Path

import pandas as pd

from src.gowri_proj import analysis, dashboard, db
from src.gowri_proj.parser import ReportMeta

TEMPLATES = Path(__file__).parent.parent / "src" / "gowri_proj" / "templates"


def _summary(tmp_path, company):
    meta = ReportMeta(company, "CITY", date(2026, 6, 1), date(2026, 6, 30))
    df = pd.DataFrame(
        [{"brand": "B", "sku": "S", "opening_stock": 5.0, "purchase": 0.0, "purchase_free": 0.0,
          "other_receipt": 0.0, "sales": 1.0, "sales_free": 0.0, "other_issue": 0.0,
          "closing_stock": 4.0, "value": 4.0}]
    )  # fmt: skip
    with db.connect(str(tmp_path / "t.db")) as conn:
        db.import_report(conn, df, meta, "jun.xls")
        return analysis.summarize_history(db.load_all_entries(conn))


def test_standalone_dashboard_title_is_escaped(tmp_path):
    page = dashboard.render_html(_summary(tmp_path, "<b>A&B</b>"))
    assert "<title>&lt;b&gt;A&amp;B&lt;/b&gt; — Inventory Dashboard</title>" in page


def test_placeholder_text_in_company_name_is_left_alone(tmp_path):
    page = dashboard.render_html(_summary(tmp_path, "X __DATA_JSON__ Y"))
    assert "<title>X __DATA_JSON__ Y — Inventory Dashboard</title>" in page
    assert page.count('"company": "X __DATA_JSON__ Y"') == 1


def test_modal_error_message_is_escaped():
    # Server error messages can quote filenames and cell text.
    base = (TEMPLATES / "base.html").read_text()
    assert "Couldn't load details — ${escapeHtml(err.message)}" in base
    assert "${err.message}" not in base
