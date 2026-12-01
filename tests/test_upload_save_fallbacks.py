"""Saving an upload on Windows: every way the pharmacy PC refused it.

The stock-statement upload failed with "[WinError 5] Access is denied" on
renaming the staged .upload-*.xls into uploads/2627/ — on every retry and
after restarting — so a month couldn't be imported at all. Windows refuses
that rename for unrelated reasons that look the same from Python; each is
emulated here (os.replace is patched to behave as Windows does)."""

import io
import os
import shutil
import stat
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from src.gowri_proj import db
from src.gowri_proj.webapp import create_app
from tests.test_upload_replace_retry import _write_stock_statement

REAL_REPLACE = os.replace
REAL_COPY = shutil.copyfile
DEST_REL = "2627/stocknsales0826.xls"


def windows_replace(src, dst):
    """os.replace with Windows' rule: a read-only destination is never replaced."""
    if os.path.exists(dst) and not os.stat(dst).st_mode & stat.S_IWRITE:
        raise PermissionError(13, "Access is denied")
    return REAL_REPLACE(src, dst)


def always_denied(*a, **k):
    raise PermissionError(13, "Access is denied")


@pytest.fixture
def setup(tmp_path):
    app = create_app(db_path=str(tmp_path / "t.db"), uploads_dir=str(tmp_path / "uploads"),
                     log_dir=str(tmp_path / "logs"))  # fmt: skip
    app.config["PROPAGATE_EXCEPTIONS"] = False
    src = tmp_path / "stocknsales0826.xls"
    _write_stock_statement(src)
    dest = tmp_path / "uploads" / DEST_REL
    return app, src, dest


def _upload(app, src, url="/api/upload", name="stocknsales0826.xls"):
    with app.test_client() as c:
        return c.post(url, data={"file": (io.BytesIO(src.read_bytes()), name)},
                      headers={"X-CSRF-Token": app.config["CSRF_TOKEN"]},
                      content_type="multipart/form-data")  # fmt: skip


def _no_sleep():
    return patch("src.gowri_proj.web_helpers.time.sleep")


def _reports(app):
    with db.connect(app.config["DB_PATH"]) as conn:
        return len(db.list_reports(conn))


def test_read_only_destination_is_replaced(setup):
    app, src, dest = setup
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"an older export")
    os.chmod(dest, stat.S_IREAD)
    with patch("src.gowri_proj.web_helpers.os.replace", windows_replace), _no_sleep():
        resp = _upload(app, src)
    assert resp.status_code == 200, resp.get_json()
    assert dest.read_bytes() == src.read_bytes()


def test_identical_file_already_in_place_needs_no_move(setup):
    app, src, dest = setup
    dest.parent.mkdir(parents=True)
    shutil.copyfile(src, dest)
    with patch("src.gowri_proj.web_helpers.os.replace", always_denied), _no_sleep():
        resp = _upload(app, src)
    assert resp.status_code == 200, resp.get_json()
    assert _reports(app) == 1
    assert not list(dest.parent.parent.glob(".upload-*"))  # staged file cleaned up


def test_refused_rename_and_copy_still_import_the_month(setup):
    app, src, dest = setup
    with (
        patch("src.gowri_proj.web_helpers.os.replace", always_denied),
        patch("src.gowri_proj.web_helpers.shutil.copyfile", always_denied),
        _no_sleep(),
    ):
        resp = _upload(app, src)
    body = resp.get_json()
    assert resp.status_code == 200, body
    assert _reports(app) == 1
    assert "Imported" in body["warning"] and "Checked:" in body["warning"]
    assert "folder writable: yes" in body["warning"] and "upload readable: yes" in body["warning"]
    assert not dest.exists()
    log = (Path(app.config["DB_PATH"]).parent / "logs" / "error.log").read_text()
    assert "Couldn't save upload" in log and "Copy:" in log

    # Once Windows lets it, uploading the same file again just works —
    # it isn't rejected as "already imported under a different filename".
    again = _upload(app, src)
    assert again.status_code == 200, again.get_json()
    assert again.get_json()["warning"] is None
    assert dest.read_bytes() == src.read_bytes()
    assert _reports(app) == 1


def test_half_written_copy_is_removed(setup):
    app, src, dest = setup

    def partial_copy(a, b):
        Path(b).write_bytes(b"half")
        raise PermissionError(13, "Access is denied")

    with (
        patch("src.gowri_proj.web_helpers.os.replace", always_denied),
        patch("src.gowri_proj.web_helpers.shutil.copyfile", partial_copy),
        _no_sleep(),
    ):
        resp = _upload(app, src)
    assert resp.status_code == 200 and resp.get_json()["warning"]
    assert not dest.exists()


def test_locked_different_file_at_destination_is_reported_not_overwritten(setup):
    app, src, dest = setup
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"a different file someone has open")
    copies = []
    with (
        patch("src.gowri_proj.web_helpers.os.replace", always_denied),
        patch("src.gowri_proj.web_helpers.shutil.copyfile", lambda *a: copies.append(a)),
        _no_sleep(),
    ):
        resp = _upload(app, src)
    assert resp.status_code == 500
    assert "already saved at" in resp.get_json()["error"]
    assert "destination exists: yes" in resp.get_json()["error"]
    # Never copied over the existing file (only to a fresh sibling, to be
    # swapped in atomically — refused here), and no sibling left behind.
    assert all(Path(target) != dest for _, target in copies)
    assert not list(dest.parent.glob(".upload-copy-*"))
    assert dest.read_bytes() == b"a different file someone has open"
    assert _reports(app) == 0


def test_item_list_upload_uses_the_same_fallbacks(setup, tmp_path):
    app, _, _ = setup
    from tests.test_webapp_catalog_upload import _write_item_list

    lst = tmp_path / "list.xlsx"
    _write_item_list(
        lst, [("brand", "C"), ("item", "C1", "X TAB", "10S", 1.0, 1.0, 12.0, "3004", "X")]
    )
    with patch("src.gowri_proj.web_helpers.os.replace", always_denied), _no_sleep():
        resp = _upload(app, lst, "/api/upload-item-list", "list.xlsx")
    assert resp.status_code == 200, resp.get_json()
    assert (tmp_path / "uploads" / "item_catalog.xlsx").read_bytes() == lst.read_bytes()


def test_old_leftover_staged_files_are_swept(setup):
    app, src, _ = setup
    uploads = Path(app.config["UPLOADS_DIR"])
    uploads.mkdir(parents=True, exist_ok=True)
    old, fresh = uploads / ".upload-old.xls", uploads / ".upload-fresh.xls"
    old.write_bytes(b"x")
    fresh.write_bytes(b"x")
    long_ago = time.time() - 2 * 3600
    os.utime(old, (long_ago, long_ago))
    assert _upload(app, src).status_code == 200
    assert not old.exists() and fresh.exists()


def test_failed_save_doesnt_let_an_older_overlapping_file_win_the_next_rescan(tmp_path):
    """The upload that couldn't keep its file is fingerprinted with the
    upload time, not mtime 0 — or an older overlapping partial export left
    in uploads/ would count as "more recently saved" on the next rescan and
    replace the month just uploaded."""
    from src.gowri_proj.sync import sync_folder
    from tests.test_sync_overlapping_files import _write

    uploads = tmp_path / "uploads"
    (uploads / "2627").mkdir(parents=True)
    _write(
        uploads / "2627" / "stocknsales_9.8.xlsx", "01/Aug/2026", "09/Aug/2026", "2026-08-09T08:52"
    )
    app = create_app(
        db_path=str(tmp_path / "t.db"), uploads_dir=str(uploads), log_dir=str(tmp_path / "logs")
    )
    with db.connect(app.config["DB_PATH"]) as conn:
        sync_folder(conn, str(uploads))  # the partial is imported first

    full = tmp_path / "stocknsales0826.xlsx"
    _write(full, "01/Aug/2026", "31/Aug/2026", "2026-09-01T09:00")
    with (
        patch("src.gowri_proj.web_helpers.os.replace", always_denied),
        patch("src.gowri_proj.web_helpers.shutil.copyfile", always_denied),
        _no_sleep(),
    ):
        resp = _upload(app, full, name="stocknsales0826.xlsx")
    assert resp.status_code == 200 and resp.get_json()["warning"]

    with db.connect(app.config["DB_PATH"]) as conn:
        result = sync_folder(conn, str(uploads))
        periods = [(r.period_start.date().isoformat(), r.period_end.date().isoformat())
                   for r in db.list_reports(conn).itertuples()]  # fmt: skip
    assert periods == [("2026-08-01", "2026-08-31")]
    assert result.imported == []
    assert [s[0] for s in result.superseded] == ["2627/stocknsales_9.8.xlsx"]


def test_item_list_replaces_the_current_one_when_the_upload_itself_is_held(setup, tmp_path):
    """Month 2 onwards item_catalog.xlsx already exists. If something holds
    the staged upload (not the destination), renaming it fails — a fresh
    copy is made and swapped in instead."""
    app, _, _ = setup
    from tests.test_webapp_catalog_upload import _write_item_list

    first, second = tmp_path / "first.xlsx", tmp_path / "second.xlsx"
    _write_item_list(
        first, [("brand", "C"), ("item", "C1", "X TAB", "10S", 1.0, 1.0, 12.0, "3004", "X")]
    )
    _write_item_list(second, [("brand", "C"), ("item", "C2", "Y TAB", "10S", 1.0, 1.0, 12.0, "3004", "Y")],
                     as_of="10/09/2026")  # fmt: skip
    assert _upload(app, first, "/api/upload-item-list", "list.xlsx").status_code == 200

    def staged_file_held(src, dst):
        name = os.path.basename(src)
        if name.startswith(".upload-") and not name.startswith(".upload-copy-"):
            raise PermissionError(13, "Access is denied")
        return REAL_REPLACE(src, dst)

    with patch("src.gowri_proj.web_helpers.os.replace", staged_file_held), _no_sleep():
        resp = _upload(app, second, "/api/upload-item-list", "list.xlsx")
    assert resp.status_code == 200, resp.get_json()
    catalog = Path(app.config["UPLOADS_DIR"]) / "item_catalog.xlsx"
    assert catalog.read_bytes() == second.read_bytes()
    assert not list(catalog.parent.glob(".upload-copy-*"))
