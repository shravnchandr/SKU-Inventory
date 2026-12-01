"""A Review decision no longer costs a dashboard rebuild, and parallel
requests share one rebuild instead of each doing their own."""

import threading
import time
from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest
from flask import g

from src.gowri_proj import datacache, db, identity
from src.gowri_proj.parser import ReportMeta
from src.gowri_proj.webapp import create_app


def _row(sku, opening, closing):
    return {
        "brand": "BRAND", "sku": sku, "opening_stock": opening, "purchase": 0.0,
        "purchase_free": 0.0, "other_receipt": 0.0, "sales": 0.0, "sales_free": 0.0,
        "other_issue": 0.0, "closing_stock": closing, "value": closing * 10,
    }  # fmt: skip


@pytest.fixture
def app(tmp_path):
    path = str(tmp_path / "t.db")
    with db.connect(path) as conn:
        # Stock carried over from one name to a differently worded one:
        # a rename suggestion waiting for review.
        db.import_report(
            conn,
            pd.DataFrame([_row("AMLOKIND 5MG TAB", 5, 5)]),
            ReportMeta("T", "C", date(2026, 5, 1), date(2026, 5, 31)),
            "may.xls",
        )
        db.import_report(conn, pd.DataFrame([_row("AMLOKIND AT 5MG TAB", 5, 5)]),
                         ReportMeta("T", "C", date(2026, 6, 1), date(2026, 6, 30)), "jun.xls")  # fmt: skip
    return create_app(db_path=path, uploads_dir=str(tmp_path / "u"))


def _decide(c, app, decision):
    return c.post(
        "/api/sku-merges",
        json={
            "old_name": "AMLOKIND 5MG TAB",
            "new_name": "AMLOKIND AT 5MG TAB",
            "decision": decision,
        },
        headers={"X-CSRF-Token": app.config["CSRF_TOKEN"]},
    )


def test_review_count_after_a_decision_skips_the_summary(app):
    c = app.test_client()
    assert c.get("/dashboard").status_code == 200  # warm cache
    assert c.get("/api/review-count").get_json()["pending"] == 1
    assert _decide(c, app, "merge").status_code == 200
    with patch.object(datacache, "summarize_history", wraps=datacache.summarize_history) as spy:
        assert c.get("/api/review-count").get_json()["pending"] == 0
    spy.assert_not_called()


def test_the_next_page_still_sees_the_decision(app):
    c = app.test_client()
    c.get("/dashboard")
    _decide(c, app, "merge")
    c.get("/api/review-count")  # identity rebuilt, summary left stale
    with patch.object(datacache, "summarize_history", wraps=datacache.summarize_history) as spy:
        page = c.get("/dashboard").get_data(as_text=True)
    spy.assert_called_once()
    assert "AMLOKIND 5MG TAB" not in page.split('id="data"')[1].split("</script>")[0]


def test_parallel_requests_share_one_rebuild(app):
    data = datacache.DataCache(app)
    real = identity.resolve
    calls = []

    def slow_resolve(*a, **k):
        calls.append(1)
        time.sleep(0.3)
        return real(*a, **k)

    def worker():
        with app.test_request_context("/"):
            data.get_current_data()
            assert g.identity is not None

    with patch.object(identity, "resolve", slow_resolve):
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert len(calls) == 1


def test_company_name_without_building_anything(app):
    data = datacache.DataCache(app)
    with app.test_request_context("/"), patch.object(db, "list_reports") as spy:
        assert data.company_name() == "T"
    spy.assert_not_called()
