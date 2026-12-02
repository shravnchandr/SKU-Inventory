"""The Dead stock list with the staff's notes: filled in from what earlier
uploads recorded, with items that have no notes yet marked "Newly added"."""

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
    """Two items sitting unsold for five months (dead stock), and one
    selling steadily (not on the list)."""
    app = create_app(db_path=str(tmp_path / "t.db"), uploads_dir=str(tmp_path / "u"))
    with db.connect(app.config["DB_PATH"]) as conn:
        for i, (start, end) in enumerate(MONTHS):
            rows = [_row("DOLO CREAM", 4), _row("ZINC TAB", 2), _row("FAST SELLER", 10, sales=10)]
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
    assert headers[-4:] == ["EXPIRY", "SUPPLIER", "Category", "List status"]
    assert set(rows) == {"DOLO CREAM", "ZINC TAB"}  # FAST SELLER isn't dead
    assert all(r["List status"] == "Newly added" for r in rows.values())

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
    assert dolo["List status"] == "Carried over"
    assert rows["ZINC TAB"]["List status"] == "Newly added"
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
    assert rows["DOLO CREAM"]["List status"] == "Carried over"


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
