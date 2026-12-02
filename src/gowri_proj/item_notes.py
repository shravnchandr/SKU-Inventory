"""The staff's notes on dead stock: expiry, supplier, category.

How the pharmacy works through dead stock each month: download the list,
write each item's expiry date, the supplier it goes back to, and its
category (cosmetic, medicine…) in three extra columns, and act on it. An
item close to expiry can't go back as "non-moving" and has to wait until it
expires to go back as expired, so the same items come back month after
month. Without this, last month's notes had to be copied across by hand
(or by pasting both files into an AI).

So: the downloaded list comes with every note recorded so far filled in,
and marks the items with nothing noted yet "Newly added", for filtering on
in Excel. "Nothing noted", not "not on an earlier list": the September file
also carried an Overstock sheet nobody had filled in, and counting its rows
as already gone through hid 681 items that still needed notes. Uploading the filled-in file back stores its notes (db.item_notes).

Notes are stored under the name as written in the sheet and matched to an
item through the name grouping when the list is built, so an item renamed
or retagged "(NON)" between months keeps its notes.
"""

from __future__ import annotations

import io
import math
import re
from datetime import date, datetime

import pandas as pd

from . import identity
from .analysis import InventorySummary
from .dashboard import _round_records, _table_columns

# The columns as the pharmacy's own sheets name them, so a file downloaded
# from here, filled in and uploaded back round-trips unchanged.
NOTE_HEADERS = {"expiry": "EXPIRY", "supplier": "SUPPLIER", "category": "Category"}
LIST_STATUS_HEADER = "List status"
NEWLY_ADDED = "Newly added"
CARRIED_OVER = "Carried over"


class NotesFileError(ValueError):
    """An uploaded file with nothing in it that looks like a notes sheet."""


def _note_field(header: object) -> str | None:
    """Which note a column holds, from its header. Lenient, because the
    staff name them by hand: "EXPIRY"/"Expiry date", "SUPPLIER", and
    "Category" or the "EXP, COS, MEDI" the August sheet used (its values)."""
    h = re.sub(r"\s+", " ", str(header)).strip().lower()
    if not h or h == "nan":
        return None
    if "expir" in h:
        return "expiry"
    if "supplier" in h:
        return "supplier"
    if "categor" in h or ("cos" in h and "medi" in h):
        return "category"
    return None


def _clean_text(value: object) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if value is pd.NaT:
        return None
    s = str(value).strip()
    return s or None


def _clean_expiry(value: object) -> str | None:
    """An Excel date as YYYY-MM-DD; anything else as typed ("05/27", "NIL")."""
    if isinstance(value, (datetime, date, pd.Timestamp)):
        if pd.isna(value):
            return None
        return value.strftime("%Y-%m-%d")
    return _clean_text(value)


# Kept as typed (only trimmed): Excel's own filter already ignores case.
CLEANERS = {"expiry": _clean_expiry, "supplier": _clean_text, "category": _clean_text}


def parse_notes_file(path: str) -> tuple[list[dict], list[str]]:
    """Every row with a SKU from every sheet that has at least one note
    column, as {"sku", "expiry", "supplier", "category"} (blanks None), and
    the names of the sheets used. Sheets without a note column (a Summary,
    a comparison) are skipped. A name on more than one sheet keeps the
    first sheet's notes, filled in from later sheets where that one is blank.
    """
    if path.lower().endswith(".csv"):
        sheets = {"CSV": pd.read_csv(path, header=None, dtype=object, encoding="utf-8-sig")}
    else:
        sheets = pd.read_excel(path, sheet_name=None, header=None, dtype=object)
    by_sku: dict[str, dict] = {}
    used: list[str] = []
    for sheet_name, raw in sheets.items():
        header_at = None
        for i in range(min(len(raw), 15)):
            if any(_clean_text(v) and str(v).strip().upper() == "SKU" for v in raw.iloc[i]):
                header_at = i
                break
        if header_at is None:
            continue
        headers = list(raw.iloc[header_at])
        sku_col = next(j for j, v in enumerate(headers) if str(v).strip().upper() == "SKU")
        note_cols: dict[str, int] = {}
        for j, h in enumerate(headers):
            f = _note_field(h)
            if f and f not in note_cols:
                note_cols[f] = j
        if not note_cols:
            continue
        used.append(str(sheet_name))
        for _, row in raw.iloc[header_at + 1 :].iterrows():
            sku = _clean_text(row.iloc[sku_col])
            if not sku:
                continue
            rec = by_sku.setdefault(
                sku, {"sku": sku, "expiry": None, "supplier": None, "category": None}
            )
            for f, j in note_cols.items():
                if rec[f] is None:
                    rec[f] = CLEANERS[f](row.iloc[j])
    if not used:
        raise NotesFileError(
            "No sheet in this file has a SKU column alongside an EXPIRY, SUPPLIER or "
            "Category column — upload the Dead stock list after filling those in."
        )
    return list(by_sku.values()), used


def notes_by_item(notes: pd.DataFrame, resolution: identity.Resolution | None) -> dict[str, dict]:
    """Stored notes keyed by the item they belong to now (its display name),
    newest upload winning field by field. Only items with at least one
    note are included. ``notes`` is db.get_item_notes (oldest upload first)."""
    names = resolution.display_name if resolution is not None else {}
    out: dict[str, dict] = {}
    for rec in notes.to_dict(orient="records"):
        key = names.get(rec["sku"], rec["sku"])
        cur = out.setdefault(key, {"expiry": None, "supplier": None, "category": None})
        for f in ("expiry", "supplier", "category"):
            v = rec[f]
            if v is not None and not (isinstance(v, float) and math.isnan(v)):
                cur[f] = v  # later uploads come later, so they win
    return {k: v for k, v in out.items() if any(v.values())}


def _expiry_cell(value: str | None):
    """A real date where the note is one, so Excel sorts and filters it."""
    if value and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    return value


def dead_stock_notes_workbook(summary: InventorySummary, notes: dict[str, dict]) -> bytes:
    """The Dead stock list (same columns as the Dashboard's Export CSV,
    highest value first) with EXPIRY, SUPPLIER, Category filled in from
    ``notes`` and a "List status" column: "Newly added" for items with
    nothing noted yet — the ones to fill in — highlighted yellow."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    columns = _table_columns(summary.meta.trailing_days) + [("days_since_activity", "Days dead")]
    rows = sorted(_round_records(summary.dead_stock), key=lambda r: -(r.get("value") or 0))

    wb = Workbook()
    ws = wb.active
    ws.title = "Dead Stock"
    headers = [label for _, label in columns] + list(NOTE_HEADERS.values()) + [LIST_STATUS_HEADER]
    ws.append(headers)
    new_fill = PatternFill("solid", fgColor="FFF2CC")
    for r in rows:
        note = notes.get(r["sku"])
        values = []
        for key, _ in columns:
            v = r.get(key)
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                v = None
            values.append("" if key == "brand" and v is None else v)
        values += [
            _expiry_cell(note["expiry"]) if note else None,
            note["supplier"] if note else None,
            note["category"] if note else None,
            CARRIED_OVER if note is not None else NEWLY_ADDED,
        ]
        ws.append(values)
        if note is None:
            for c in ws[ws.max_row]:
                c.fill = new_fill

    for c in ws[1]:
        c.font = Font(bold=True)
    expiry_col = len(columns) + 1
    value_col = [k for k, _ in columns].index("value") + 1
    for row in ws.iter_rows(min_row=2):
        row[expiry_col - 1].number_format = "mmm-yy"  # how the staff write them
        row[value_col - 1].number_format = "#,##0.00"
    for col_cells in ws.iter_cols():
        length = max((len(str(c.value)) for c in col_cells if c.value is not None), default=8)
        ws.column_dimensions[col_cells[0].column_letter].width = min(length + 2, 40)
    ws.column_dimensions[ws.cell(row=1, column=expiry_col).column_letter].width = 10
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
