"""load_all_entries / load_entries_for_reports attach report columns in
Python instead of a SQL JOIN — same frame, same dtypes."""

from datetime import date

import pandas as pd

from src.gowri_proj import db
from src.gowri_proj.parser import ReportMeta

OLD_JOIN = (
    "SELECT e.*, r.period_start, r.period_end, r.period_days, r.company, r.location "
    "FROM stock_entries e JOIN reports r ON r.id = e.report_id"
)


def _entries(*skus):
    return pd.DataFrame(
        [{"brand": "B", "sku": s, "opening_stock": 1.0, "purchase": 2.0, "purchase_free": 0.0,
          "other_receipt": 0.0, "sales": 1.0, "sales_free": 0.0, "other_issue": 0.0,
          "closing_stock": 2.0, "value": 20.0} for s in skus]
    )  # fmt: skip


def _seed(path):
    with db.connect(path) as conn:
        db.import_report(
            conn,
            _entries("A", "B"),
            ReportMeta("CO", "LOC", date(2026, 5, 1), date(2026, 5, 31)),
            "may.xls",
        )
        db.import_report(conn, _entries("A", "C", "D"), ReportMeta("CO", None, date(2026, 6, 1), date(2026, 6, 30)), "jun.xls")  # fmt: skip


def _by_id(df):
    return df.sort_values("id").reset_index(drop=True)


def test_same_as_the_old_join(tmp_path):
    path = str(tmp_path / "t.db")
    _seed(path)
    with db.connect(path) as conn:
        old = pd.read_sql(OLD_JOIN, conn, parse_dates=["period_start", "period_end"])
        new = db.load_all_entries(conn)
    pd.testing.assert_frame_equal(_by_id(new), _by_id(old))


def test_subset_and_empty_match_the_old_join(tmp_path):
    path = str(tmp_path / "t.db")
    _seed(path)
    with db.connect(path) as conn:
        ids = sorted(db.get_report_ids(conn))
        old = pd.read_sql(f"{OLD_JOIN} WHERE e.report_id = ?", conn, params=[ids[1]],
                          parse_dates=["period_start", "period_end"])  # fmt: skip
        pd.testing.assert_frame_equal(
            _by_id(db.load_entries_for_reports(conn, [ids[1]])), _by_id(old)
        )
        empty = db.load_entries_for_reports(conn, [])
    assert empty.empty and list(empty.columns) == list(old.columns)
