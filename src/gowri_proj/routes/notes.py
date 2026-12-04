"""The Dead stock list with the staff's notes (item_notes.py): download it
filled in, upload it back once more notes are written."""

from __future__ import annotations

from pathlib import Path

from flask import Flask, Response, jsonify, request

from .. import db
from ..datacache import DataCache
from ..item_notes import (
    NotesFileError,
    dead_stock_notes_workbook,
    notes_by_item,
    parse_notes_file,
)
from ..web_helpers import _staged_upload, _validate_upload


def register(app: Flask, data: DataCache) -> None:
    get_current_data = data.get_current_data
    current_identity = data.current_identity

    @app.get("/api/dead-stock/notes.xlsx")
    def api_dead_stock_notes_xlsx():
        """The Dashboard's "Excel with notes" button."""
        _, summary, thresholds = get_current_data()
        if summary is None:
            return jsonify(error="No reports imported yet — nothing to export."), 404
        with db.connect(app.config["DB_PATH"]) as conn:
            notes = db.get_item_notes(conn)
        content = dead_stock_notes_workbook(
            summary, notes_by_item(notes, current_identity()), thresholds["dead_stock_days"]
        )
        filename = f"dead_stock_with_notes_{summary.meta.latest_period_end.isoformat()}.xlsx"
        return Response(
            content,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/dead-stock/notes")
    def api_dead_stock_notes_upload():
        """A filled-in list uploaded back. The file itself isn't kept: its
        notes are what matter, and they're stored."""
        file = request.files.get("file")
        filename, error = _validate_upload(file)
        if error:
            return error
        with _staged_upload(file, filename, Path(app.config["UPLOADS_DIR"])) as tmp_path:
            try:
                rows, sheets = parse_notes_file(str(tmp_path))
            except NotesFileError as e:
                return jsonify(error=str(e)), 400
            except Exception:
                app.logger.exception("Couldn't read notes file %s", file.filename)
                return jsonify(error="Couldn't read this file as an Excel workbook."), 400
        if not rows:
            return jsonify(error="No items found under the SKU column."), 400
        resolution = current_identity()
        display_name = resolution.display_name if resolution is not None else {}
        with db.connect(app.config["DB_PATH"]) as conn:
            db.save_item_notes(conn, rows, file.filename, display_name)
        noted = [r for r in rows if r["expiry"] or r["supplier"] or r["category"]]
        known = set(display_name) | set(display_name.values())
        return jsonify(
            status="saved",
            items=len(rows),
            with_notes=len(noted),
            # Only rows that were stored: the message says they're kept anyway.
            unknown=sum(1 for r in noted if r["sku"] not in known),
            sheets=sheets,
        )
