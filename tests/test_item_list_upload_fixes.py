"""Item list handling: which sheet it's on, the saved file's extension,
wide sheets, and reading a dropped-in list once."""

import io

import openpyxl
import xlwt

from src.gowri_proj import db, parser, sync
from src.gowri_proj.parser import is_item_list, parse_item_list
from src.gowri_proj.webapp import create_app

HEADER = ["Code", "Product", "Packing", "M.R.P.", "By.Rate", "Tax%", "Sp.Rate", "HSN", "Long Name"]


def _fill(ws, as_of="09/08/2026", extra_cols=0):
    ws.append(["JANHAVI MEDICALS"])
    ws.append(["BANGALORE"])
    ws.append([f"Item List as on {as_of}"])
    ws.append(HEADER + [None] * extra_cols)
    ws.append(["CIPLA"])
    ws.append(["C001", "ARKAMIN 0.1MG TAB", "10S", 20.0, 15.0, 12.0, None, "3004", "ARKAMIN"]
              + ([None] * (extra_cols - 1) + ["x"] if extra_cols else []))  # fmt: skip


def _post(app, url, path, filename):
    return app.test_client().post(
        url,
        data={"file": (io.BytesIO(path.read_bytes()), filename)},
        headers={"X-CSRF-Token": app.config["CSRF_TOKEN"]},
        content_type="multipart/form-data",
    )


def _first_sheet_list(path, **kw):
    wb = openpyxl.Workbook()
    wb.active.title = "Sheet1"
    _fill(wb.active, **kw)
    wb.save(path)


def test_item_list_on_the_first_sheet_parses(tmp_path):
    path = tmp_path / "list.xlsx"
    _first_sheet_list(path)
    assert is_item_list(str(path))
    df, meta = parse_item_list(str(path))
    assert list(df["code"]) == ["C001"]
    assert meta.as_of.isoformat() == "2026-08-09"


def test_wide_item_list_is_recognised_on_rescan(tmp_path):
    # 15+ columns pass the stock statement's column check, so this used to
    # come back as "No reporting period found" rather than an item list.
    _first_sheet_list(tmp_path / "list.xlsx", extra_cols=8)
    with db.connect(str(tmp_path / "t.db")) as conn:
        r = sync.sync_folder(conn, str(tmp_path))
        assert r.errors == []
        assert r.item_lists == ["list.xlsx"]
        assert db.get_item_catalog_meta(conn)["item_count"] == 1


def test_wide_item_list_in_stock_statement_box_names_the_right_box(tmp_path):
    path = tmp_path / "list.xlsx"
    _first_sheet_list(path, extra_cols=8)
    app = create_app(db_path=str(tmp_path / "t.db"), uploads_dir=str(tmp_path / "u"))
    resp = _post(app, "/api/upload", path, "list.xlsx")
    assert resp.status_code == 422
    assert "item list" in resp.get_json()["error"]


def test_rescan_reads_a_first_sheet_item_list_once(tmp_path, monkeypatch):
    _first_sheet_list(tmp_path / "list.xlsx")
    calls = []
    real = parser._read_excel_safely
    monkeypatch.setattr(
        parser, "_read_excel_safely", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    with db.connect(str(tmp_path / "t.db")) as conn:
        sync.sync_folder(conn, str(tmp_path))
    assert len(calls) == 1


def _xls_list(path):
    # A real OLE2 .xls (what an older POS export produces), list on Sheet1.
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Sheet1")
    rows = [["JANHAVI MEDICALS"], ["BANGALORE"], ["Item List as on 09/08/2026"], HEADER, ["CIPLA"],
            ["C001", "ARKAMIN 0.1MG TAB", "10S", 20.0, 15.0, 12.0, "", "3004", "ARKAMIN"]]  # fmt: skip
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            ws.write(r, c, v)
    wb.save(str(path))


def test_xls_upload_is_saved_as_xls_and_replaces_the_xlsx(tmp_path):
    xls = tmp_path / "list.xls"
    _xls_list(xls)
    uploads = tmp_path / "u"
    uploads.mkdir()
    (uploads / "item_catalog.xlsx").write_bytes(b"stale")
    app = create_app(db_path=str(tmp_path / "t.db"), uploads_dir=str(uploads))
    resp = _post(app, "/api/upload-item-list", xls, "list.xls")
    assert resp.status_code == 200, resp.get_json()
    assert (uploads / "item_catalog.xls").read_bytes() == xls.read_bytes()
    assert not (uploads / "item_catalog.xlsx").exists()
    with db.connect(str(tmp_path / "t.db")) as conn:
        assert db.get_watched_file(conn, "item_catalog.xls")["status"] == "item_list"
        assert db.get_watched_file(conn, "item_catalog.xlsx") is None
