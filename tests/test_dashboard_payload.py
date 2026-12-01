"""The web Dashboard no longer embeds every stocked SKU: a value-segment
tile's rows come from /api/value-segments when it's clicked. The offline
CLI dashboard still embeds them (it has no server to ask)."""

import json
import re
from datetime import date

import pandas as pd
import pytest

from src.gowri_proj import analysis, dashboard, db
from src.gowri_proj.dashboard import SEGMENT_ROW_COLUMNS
from src.gowri_proj.parser import ReportMeta
from src.gowri_proj.webapp import create_app


def _row(sku, closing, sales, value):
    return {"brand": "B", "sku": sku, "opening_stock": closing + sales, "purchase": 0.0,
            "purchase_free": 0.0, "other_receipt": 0.0, "sales": sales, "sales_free": 0.0,
            "other_issue": 0.0, "closing_stock": closing, "value": value}  # fmt: skip


@pytest.fixture
def app(tmp_path):
    path = str(tmp_path / "t.db")
    rows = [_row(f"SKU {i:02d}", 10 + i, 30 - i, 1000.0 - 37 * i) for i in range(25)]
    with db.connect(path) as conn:
        db.import_report(
            conn,
            pd.DataFrame(rows),
            ReportMeta("T", "C", date(2026, 6, 1), date(2026, 6, 30)),
            "jun.xls",
        )
    return create_app(db_path=path, uploads_dir=str(tmp_path / "u"))


def _page_data(html):
    return json.loads(re.search(r'<script[^>]*id="data"[^>]*>(.*?)</script>', html, re.DOTALL).group(1))


def test_web_dashboard_leaves_segment_rows_out(app):
    data = _page_data(app.test_client().get("/dashboard").get_data(as_text=True))
    assert data["value_segment_skus"] == []
    assert sum(s["count"] for s in data["value_segments"]) == 25


def test_each_tile_api_returns_exactly_its_rows(app):
    c = app.test_client()
    data = _page_data(c.get("/dashboard").get_data(as_text=True))
    seen = 0
    for seg in data["value_segments"]:
        rows = c.get(
            f"/api/value-segments?tier={seg['tier']}&movement={seg['movement']}"
        ).get_json()["rows"]
        assert len(rows) == seg["count"]
        assert all(r["tier"] == seg["tier"] and r["movement"] == seg["movement"] for r in rows)
        assert [r["value"] for r in rows] == sorted((r["value"] for r in rows), reverse=True)
        assert all(set(r) == set(SEGMENT_ROW_COLUMNS) for r in rows)
        seen += len(rows)
    assert seen == 25


def test_unknown_segment_is_rejected(app):
    assert app.test_client().get("/api/value-segments?tier=Z&movement=fast").status_code == 400


def test_standalone_dashboard_still_embeds_rows_without_unused_fields(app, tmp_path):
    with db.connect(app.config["DB_PATH"]) as conn:
        summary = analysis.summarize_history(db.load_all_entries(conn))
    data = _page_data(dashboard.render_html(summary))
    assert len(data["value_segment_skus"]) == 25
    assert set(data["value_segment_skus"][0]) == set(SEGMENT_ROW_COLUMNS)  # no status/segment
