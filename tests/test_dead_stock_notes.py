"""The Dead stock list with the staff's notes: filled in from what earlier
uploads recorded, the month each item became dead stock, and items with
no notes yet marked "Needs notes"."""

import io
from datetime import date

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook

from src.gowri_proj import db
from src.gowri_proj.item_notes import parse_notes_file
from src.gowri_proj.parser import TIDY_COLUMNS, ReportMeta
from src.gowri_proj.webapp import create_app

MONTHS = [
    (date(2026, m, 1), date(2026, m, d)) for m, d in ((5, 31), (6, 30), (7, 31), (8, 31), (9, 30))
]


def _row(sku, stock, sales=0.0):
    return {"brand": "BR", "sku": sku, "opening_stock": stock + sales, "purchase": 0.0,
            "purchase_free": 0.0, "other_receipt": 0.0, "sales": sales, "sales_free": 0.0,
            "other_issue": 0.0, "closing_stock": stock, "value": stock * 100.0}  # fmt: skip


@pytest.fixture
def client(tmp_path):
    """May-Sep: two items sitting unsold the whole time (dead stock), one
    that last sold in June (dead since September: 30 Jun + 90 days), and
    one selling steadily (not on the list)."""
    app = create_app(db_path=str(tmp_path / "t.db"), uploads_dir=str(tmp_path / "u"))
    with db.connect(app.config["DB_PATH"]) as conn:
        for i, (start, end) in enumerate(MONTHS):
            rows = [_row("DOLO CREAM", 4), _row("ZINC TAB", 2), _row("FAST SELLER", 10, sales=10),
                    _row("JUNE SELLER", 3, sales=1 if start.month == 6 else 0)]  # fmt: skip
            db.import_report(conn, pd.DataFrame(rows, columns=TIDY_COLUMNS),
                             ReportMeta("T", "T", start, end), f"m{i}.xls")  # fmt: skip
    with app.test_client() as c:
        yield c, app, tmp_path


def _xlsx(tmp_path, name, sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    path = tmp_path / name
    wb.save(path)
    return path


def _upload(c, app, path):
    return c.post(
        "/api/dead-stock/notes",
        data={"file": (open(path, "rb"), path.name)},
        headers={"X-CSRF-Token": app.config["CSRF_TOKEN"]},
        content_type="multipart/form-data",
    )


def _download(c):
    resp = c.get("/api/dead-stock/notes.xlsx")
    assert resp.status_code == 200
    ws = load_workbook(io.BytesIO(resp.data))["Dead Stock"]
    headers = [c.value for c in ws[1]]
    rows = {r[1]: dict(zip(headers, r)) for r in ws.iter_rows(min_row=2, values_only=True)}
    return ws, headers, rows


def test_reads_the_pharmacys_own_sheets(tmp_path):
    # August's header for the category was "EXP, COS, MEDI"; a summary
    # sheet without note columns is skipped; blanks and padding are dropped.
    path = _xlsx(tmp_path, "aug.xlsx", {
        "Summary": [["Dead stock", None], ["SKU count", 2]],
        "Sheet1": [
            ["Brand", "SKU", "Days dead", "EXPIRY", "SUPPLIER", "EXP, COS, MEDI"],
            ["BR", "DOLO CREAM", 150, date(2027, 6, 1), " MAHV ", None],
            ["BR", "ZINC TAB", 150, " 05/27", " ", "COS"],
            ["BR", None, None, None, None, None],
        ],
    })  # fmt: skip
    rows, sheets = parse_notes_file(str(path))
    assert sheets == ["Sheet1"]
    assert rows == [
        {"sku": "DOLO CREAM", "expiry": "2027-06-01", "supplier": "MAHV", "category": None},
        {"sku": "ZINC TAB", "expiry": "05/27", "supplier": None, "category": "COS"},
    ]


def test_round_trip_fills_in_notes_and_marks_the_rest_new(client):
    c, app, tmp_path = client
    _, headers, rows = _download(c)
    assert headers[-6:] == ["Days dead", "Dead since", "EXPIRY", "SUPPLIER", "Category",
                            "Needs notes"]  # fmt: skip
    assert set(rows) == {"DOLO CREAM", "ZINC TAB", "JUNE SELLER"}  # FAST SELLER isn't dead
    assert all(r["Needs notes"] == "Yes" for r in rows.values())

    path = _xlsx(tmp_path, "sep.xlsx", {"Dead Stock": [
        ["Brand", "SKU", "EXPIRY", "SUPPLIER", "Category"],
        ["BR", "DOLO CREAM", date(2027, 6, 1), "MAHV", "MEDI"],
        ["BR", "ZINC TAB", None, None, None],  # left blank: still needs notes
    ]})  # fmt: skip
    resp = _upload(c, app, path)
    assert resp.status_code == 200
    assert resp.json == {"status": "saved", "items": 2, "with_notes": 1, "unknown": 0,
                         "sheets": ["Dead Stock"]}  # fmt: skip

    ws, _, rows = _download(c)
    dolo = rows["DOLO CREAM"]
    assert (dolo["EXPIRY"].date(), dolo["SUPPLIER"], dolo["Category"]) == (
        date(2027, 6, 1),
        "MAHV",
        "MEDI",
    )
    assert dolo["Needs notes"] is None
    assert rows["ZINC TAB"]["Needs notes"] == "Yes"
    # Excel can filter on these: a real date, an autofilter, new rows highlighted.
    assert ws.auto_filter.ref
    dolo_row = next(r for r in ws.iter_rows(min_row=2) if r[1].value == "DOLO CREAM")
    zinc_row = next(r for r in ws.iter_rows(min_row=2) if r[1].value == "ZINC TAB")
    assert dolo_row[headers.index("EXPIRY")].number_format == "mmm-yy"
    assert zinc_row[0].fill.fgColor.rgb.endswith("FFF2CC")
    assert dolo_row[0].fill.fgColor.rgb in (None, "00000000")


def test_a_later_upload_wins_but_a_blank_never_erases(client):
    c, app, tmp_path = client
    _upload(c, app, _xlsx(tmp_path, "aug.xlsx", {"S": [
        ["SKU", "EXPIRY", "SUPPLIER", "Category"],
        ["DOLO CREAM", date(2027, 6, 1), "MAHV", "MEDI"],
    ]}))  # fmt: skip
    _upload(c, app, _xlsx(tmp_path, "sep.xlsx", {"S": [
        ["SKU", "SUPPLIER", "Category"],  # no EXPIRY column at all
        ["DOLO CREAM", "RSM", None],
    ]}))  # fmt: skip
    _, _, rows = _download(c)
    dolo = rows["DOLO CREAM"]
    assert (dolo["EXPIRY"].date(), dolo["SUPPLIER"], dolo["Category"]) == (
        date(2027, 6, 1),
        "RSM",
        "MEDI",
    )


def test_notes_follow_an_item_through_a_rename(client):
    # Noted under its old name; the reports now list it under a new one
    # that the Review page joined up. The note comes along.
    c, app, tmp_path = client
    _upload(c, app, _xlsx(tmp_path, "aug.xlsx", {"S": [
        ["SKU", "SUPPLIER"], ["DOLO CREAM OLD", "VM"],
    ]}))  # fmt: skip
    with db.connect(app.config["DB_PATH"]) as conn:
        db.import_report(conn, pd.DataFrame([_row("DOLO CREAM OLD", 4)], columns=TIDY_COLUMNS),
                         ReportMeta("T", "T", date(2026, 4, 1), date(2026, 4, 30)), "apr.xls")  # fmt: skip
        db.set_merge_decision(conn, "DOLO CREAM OLD", "DOLO CREAM", "merge")
    _, _, rows = _download(c)
    assert rows["DOLO CREAM"]["SUPPLIER"] == "VM"
    assert rows["DOLO CREAM"]["Needs notes"] is None


def test_upload_errors_are_plain(client):
    c, app, tmp_path = client
    resp = _upload(
        c, app, _xlsx(tmp_path, "x.xlsx", {"S": [["Brand", "SKU", "Value"], ["BR", "DOLO", 4]]})
    )
    assert resp.status_code == 400
    assert "EXPIRY, SUPPLIER or Category" in resp.json["error"]

    bad = tmp_path / "broken.xlsx"
    bad.write_bytes(b"not a workbook")
    resp = _upload(c, app, bad)
    assert resp.status_code == 400
    assert "Couldn't read" in resp.json["error"]


def test_no_data_and_dashboard_buttons(tmp_path, client):
    empty = create_app(db_path=str(tmp_path / "e.db"), uploads_dir=str(tmp_path / "eu"))
    assert empty.test_client().get("/api/dead-stock/notes.xlsx").status_code == 404
    c, _, _ = client
    page = c.get("/dashboard").data.decode()
    assert "/api/dead-stock/notes.xlsx" in page and "dead-notes-upload" in page


def test_dead_since_month(client):
    c, _, _ = client
    ws, headers, rows = _download(c)
    col = headers.index("Dead since")
    cells = {r[1].value: r[col] for r in ws.iter_rows(min_row=2)}
    # Last sold 30 June; 90 days later is 28 September.
    assert rows["JUNE SELLER"]["Dead since"].date() == date(2026, 9, 1)
    assert cells["JUNE SELLER"].number_format == "mmm yyyy"
    # Nothing since the first report (1 May): the real month is unknown,
    # only that it was dead by 1 May + 90 days. Still a date, so it sorts.
    assert rows["DOLO CREAM"]["Dead since"].date() == date(2026, 7, 1)
    assert cells["DOLO CREAM"].number_format == '"by "mmm yyyy'


def test_dead_since_follows_the_threshold(client):
    c, app, _ = client
    with db.connect(app.config["DB_PATH"]) as conn:
        current = db.get_settings(conn)
        keys = ("low_stock_days", "overstock_days", "trailing_days_target", "value_tier_a_pct",
                "value_tier_b_pct")  # fmt: skip
        db.upsert_settings(conn, dead_stock_days=60, **{k: current[k] for k in keys})
    _, _, rows = _download(c)
    assert rows["JUNE SELLER"]["Dead since"].date() == date(2026, 8, 1)  # 30 Jun + 60 days


def test_reuploading_the_download_keeps_notes_and_ignores_added_columns(client):
    # The download itself, filled in and uploaded straight back.
    c, app, tmp_path = client
    resp = c.get("/api/dead-stock/notes.xlsx")
    wb = load_workbook(io.BytesIO(resp.data))
    ws = wb["Dead Stock"]
    headers = [x.value for x in ws[1]]
    for r in ws.iter_rows(min_row=2):
        if r[1].value == "ZINC TAB":
            r[headers.index("SUPPLIER")].value = "APA"
    path = tmp_path / "filled.xlsx"
    wb.save(path)
    assert _upload(c, app, path).json["with_notes"] == 1
    _, _, rows = _download(c)
    assert rows["ZINC TAB"]["SUPPLIER"] == "APA"
    assert rows["ZINC TAB"]["Needs notes"] is None
    assert rows["DOLO CREAM"]["Needs notes"] == "Yes"


def test_an_old_name_mentioned_again_cant_bring_back_old_notes(client):
    # August noted the item under its old name. After the rename was joined
    # up, September changed its supplier under the new name. A later sheet
    # still listing the old name, with only the category filled in, mustn't
    # bring back August's supplier.
    c, app, tmp_path = client
    _upload(c, app, _xlsx(tmp_path, "aug.xlsx", {"S": [
        ["SKU", "SUPPLIER", "Category"], ["DOLO CREAM OLD", "VM", "MEDI"],
    ]}))  # fmt: skip
    with db.connect(app.config["DB_PATH"]) as conn:
        db.import_report(conn, pd.DataFrame([_row("DOLO CREAM OLD", 4)], columns=TIDY_COLUMNS),
                         ReportMeta("T", "T", date(2026, 4, 1), date(2026, 4, 30)), "apr.xls")  # fmt: skip
        db.set_merge_decision(conn, "DOLO CREAM OLD", "DOLO CREAM", "merge")
    _upload(
        c, app, _xlsx(tmp_path, "sep.xlsx", {"S": [["SKU", "SUPPLIER"], ["DOLO CREAM", "RSM"]]})
    )
    _upload(
        c, app, _xlsx(tmp_path, "oct.xlsx", {"S": [["SKU", "Category"], ["DOLO CREAM OLD", "COS"]]})
    )
    _, _, rows = _download(c)
    assert (rows["DOLO CREAM"]["SUPPLIER"], rows["DOLO CREAM"]["Category"]) == ("RSM", "COS")
    with db.connect(app.config["DB_PATH"]) as conn:  # one row per item
        assert conn.execute("SELECT sku FROM item_notes").fetchall() == [("DOLO CREAM",)]


def test_unknown_counts_only_rows_with_notes(client):
    c, app, tmp_path = client
    resp = _upload(c, app, _xlsx(tmp_path, "x.xlsx", {"S": [
        ["SKU", "SUPPLIER"], ["NOT IN ANY REPORT", "VM"], ["ALSO UNKNOWN BUT BLANK", None],
    ]}))  # fmt: skip
    assert (resp.json["with_notes"], resp.json["unknown"]) == (1, 1)
