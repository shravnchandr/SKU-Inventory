"""Imports stay inside the caller's transaction.

pandas' DataFrame.to_sql committed the whole sqlite3 connection when it
finished, so work done earlier in the same transaction became permanent
mid-operation and a later rollback couldn't undo it.
"""

import sqlite3
from datetime import date

import pandas as pd
import pytest

from src.gowri_proj import db
from src.gowri_proj.parser import ReportMeta


def _meta(start, end):
    return ReportMeta("TEST", "CITY", date.fromisoformat(start), date.fromisoformat(end))


def _entries(*skus):
    return pd.DataFrame(
        [
            {
                "brand": "B", "sku": s, "opening_stock": 1.0, "purchase": 0.0, "purchase_free": 0.0,
                "other_receipt": 0.0, "sales": 1.0, "sales_free": 0.0, "other_issue": 0.0,
                "closing_stock": 0.0, "value": 0.0,
            }
            for s in skus
        ]
    )  # fmt: skip


def _catalog(*rows):
    return pd.DataFrame(
        [
            {"code": c, "brand": "B", "product_name": n, "packing": None, "mrp": float("nan"),
             "by_rate": None, "tax_pct": None, "hsn": None, "long_name": float("nan")}
            for c, n in rows
        ]
    )  # fmt: skip


@pytest.fixture
def conn(tmp_path):
    with db.connect(str(tmp_path / "t.db")) as c:
        yield c


def test_import_report_can_be_rolled_back(conn):
    conn.commit()
    db.import_report(conn, _entries("A", "B"), _meta("2026-01-01", "2026-01-31"), "jan.xls")
    assert conn.in_transaction
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM stock_entries").fetchone()[0] == 0


def test_import_item_catalog_can_be_rolled_back(conn):
    db.import_item_catalog(conn, _catalog(("1", "OLD NAME")))
    conn.commit()
    db.import_item_catalog(conn, _catalog(("1", "NEW NAME"), ("2", "OTHER")))
    assert conn.in_transaction
    conn.rollback()
    assert conn.execute("SELECT code, product_name FROM item_catalog").fetchall() == [
        ("1", "OLD NAME")
    ]
    assert conn.execute("SELECT COUNT(*) FROM item_name_changes").fetchone()[0] == 0


def test_failed_catalog_import_leaves_old_catalog(conn):
    db.import_item_catalog(conn, _catalog(("1", "KEEP")))
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        db.import_item_catalog(conn, _catalog(("1", "X"), ("1", "Y")))
    conn.rollback()
    assert conn.execute("SELECT product_name FROM item_catalog").fetchall() == [("KEEP",)]


def test_missing_values_stored_as_null(conn):
    db.import_item_catalog(conn, _catalog(("1", "N")))
    assert conn.execute("SELECT mrp, long_name FROM item_catalog").fetchone() == (None, None)


def test_exact_period_replace_clears_old_files_fingerprint(conn):
    meta = _meta("2026-01-01", "2026-01-31")
    first = db.import_report(conn, _entries("A"), meta, "old.xls")
    db.upsert_watched_file(conn, "old.xls", 1, 1, first.report_id, "imported")
    db.import_report(conn, _entries("A"), meta, "new.xls", replace=True)
    assert db.get_watched_file(conn, "old.xls") is None
