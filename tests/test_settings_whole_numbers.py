"""Settings only accepts whole numbers: not true/false, not 15.9."""

import pytest

from src.gowri_proj.webapp import create_app

VALID = {
    "low_stock_days": 15, "overstock_days": 90, "trailing_days_target": 90,
    "dead_stock_days": 90, "value_tier_a_pct": 70, "value_tier_b_pct": 90,
}  # fmt: skip


@pytest.fixture
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), uploads_dir=str(tmp_path / "u"))
    return app.test_client(), {"X-CSRF-Token": app.config["CSRF_TOKEN"]}


@pytest.mark.parametrize("bad", [True, False, 15.9, 0.5, "15.9", None, "abc", float("inf")])
def test_non_whole_numbers_are_rejected(client, bad):
    c, h = client
    r = c.post("/api/settings", json={**VALID, "low_stock_days": bad}, headers=h)
    assert r.status_code == 400
    assert "whole number" in r.get_json()["error"]


@pytest.mark.parametrize("ok", [15, 15.0, "15"])
def test_whole_numbers_in_any_form_are_accepted(client, ok):
    c, h = client
    r = c.post("/api/settings", json={**VALID, "low_stock_days": ok}, headers=h)
    assert r.status_code == 200
    assert r.get_json()["low_stock_days"] == 15
