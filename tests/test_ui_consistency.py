"""One date format, one table style, one button style for table actions,
and copy that matches what the code does."""

import io
import re
from datetime import date
from pathlib import Path

import pytest

from src.gowri_proj import dashboard
from src.gowri_proj.analysis import display_date
from src.gowri_proj.webapp import create_app
from tests.test_upload_replace_retry import _write_stock_statement

PKG = Path(__file__).parent.parent / "src" / "gowri_proj"
T = PKG / "templates"


def test_display_date():
    assert display_date(date(2026, 10, 1)) == "1 Oct 2026"
    assert display_date("2026-12-31") == "31 Dec 2026"


@pytest.mark.parametrize("page", ["dashboard.html", "trends.html"])
def test_page_headers_show_readable_dates(page):
    js = (T / page).read_text()
    assert "As of ${DATA.meta.latest_period_end}" not in js
    assert "As of ${fmtIsoDate(DATA.meta.latest_period_end)}" in js


def test_standalone_header_shows_readable_dates():
    assert (
        "As of ${fmtIsoDate(DATA.meta.latest_period_end)}"
        in (PKG / "dashboard_template.html").read_text()
    )


def test_dates_default_to_unpadded_days():
    assert "dayPadded = false" in (T / "base.html").read_text()


def test_upload_conflict_message_has_readable_dates(tmp_path):
    app = create_app(
        db_path=str(tmp_path / "t.db"), uploads_dir=str(tmp_path / "u"), log_dir=str(tmp_path / "l")
    )
    src = tmp_path / "a.xls"
    _write_stock_statement(src)

    def up(name):
        return app.test_client().post(
            "/api/upload", data={"file": (io.BytesIO(src.read_bytes()), name)},
            headers={"X-CSRF-Token": app.config["CSRF_TOKEN"]}, content_type="multipart/form-data",
        )  # fmt: skip

    assert up("first.xls").status_code == 200
    resp = up("second.xls")  # same period, different file
    assert resp.status_code == 409
    assert "1 Aug 2026 – 31 Aug 2026" in resp.get_json()["error"]


def test_every_table_uses_the_one_style():
    for page in ["reports.html", "review.html"]:
        html = (T / page).read_text()
        # Always as a modifier of data-table, never on their own.
        assert not re.search(r'class="(reports-table|problem-files|unmatched-skus|renames)["\s]', html)
        assert "table.reports-table th, table.reports-table td" not in html
        assert "table.renames th, table.renames td" not in html


def test_table_actions_are_small_buttons_not_tab_pills():
    html = (T / "dashboard.html").read_text()
    assert 'class="tab-btn export-btn"' not in html and 'class="tab-btn show-all-btn"' not in html
    assert 'id="segment-show-all"' in html and "segment-detail-controls" not in html


def test_copy_matches_the_rules():
    settings = " ".join((T / "settings.html").read_text().split())
    assert "four numbers" not in settings
    assert "nothing sold and nothing received" in settings
    blurb = dashboard._status_blurbs(dashboard.DEFAULT_THRESHOLDS)["dead_stock"]
    assert "sold or received" in blurb and "last purchased" not in blurb


def test_redundant_header_links_are_gone_but_reports_keeps_its_next_step():
    assert "Manage reports →" not in (T / "dashboard.html").read_text()
    assert "Back to dashboard" not in (T / "trends.html").read_text()
    assert ">Reports →<" not in (T / "review.html").read_text()
    assert "View dashboard →" in (T / "reports.html").read_text()
