"""The staff's notes on dead stock: expiry, supplier, category.

How the pharmacy works through dead stock each month: download the list,
write each item's expiry date, the supplier it goes back to, and its
category (cosmetic, medicine…) in three extra columns, and act on it. An
item close to expiry can't go back as "non-moving" and has to wait until it
expires to go back as expired, so the same items come back month after
month. Without this, last month's notes had to be copied across by hand
(or by pasting both files into an AI).

So: the downloaded list comes with every note recorded so far filled in,
gives the month each item became dead stock, and marks the items with
nothing noted yet "Needs notes", for filtering on in Excel. Uploading the
filled-in file back stores its notes (db.item_notes).

"Nothing noted", not "not on an earlier list": the September file also
carried an Overstock sheet nobody had filled in, and counting its rows as
already gone through hid 681 items that still needed notes.

Each upload stores an item's notes under the name it goes by now, folding
in any earlier names (db.save_item_notes), and the list matches them to
items through the name grouping, so an item renamed or retagged "(NON)"
between months keeps its notes.
"""

from __future__ import annotations

import io
import math
import re
from datetime import date, datetime

import pandas as pd

from . import identity
from .analysis import AGING_LOOKBACK_FLOOR_DAYS, InventorySummary
from .dashboard import _round_records, _table_columns

# The columns as the pharmacy's own sheets name them, so a file downloaded
# from here, filled in and uploaded back round-trips unchanged.
NOTE_HEADERS = {"expiry": "EXPIRY", "supplier": "SUPPLIER", "category": "Category"}
DEAD_SINCE_HEADER = "Dead since"
NEEDS_NOTES_HEADER = "Needs notes"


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


def _dead_since(summary: InventorySummary, dead_stock_days: int):
    """For a row's days since activity: (first of the month it became dead
    stock, whether that's only the latest it could be).

    Became dead = its last sale or stock arrival + the dead-stock threshold,
    the same reckoning as "Days dead" (analysis._compute_dead_stock), so the
    month moves if the threshold in Settings changes. An item with nothing
    in the whole lookback (or since the first imported report) has no known
    last activity — only a bound — so its month is "by" that date.
    """
    latest = pd.Timestamp(summary.meta.latest_period_end)
    lookback_start = latest - pd.Timedelta(days=max(dead_stock_days, AGING_LOOKBACK_FLOOR_DAYS))
    unknown_from = (
        latest - max(lookback_start, pd.Timestamp(summary.meta.earliest_period_start))
    ).days

    def month(days: int):
        became = latest - pd.Timedelta(days=int(days)) + pd.Timedelta(days=dead_stock_days)
        return date(became.year, became.month, 1), int(days) >= unknown_from

    return month


def dead_stock_notes_workbook(
    summary: InventorySummary, notes: dict[str, dict], dead_stock_days: int
) -> bytes:
    """The Dead stock list (same columns as the Dashboard's Export CSV,
    highest value first) plus "Dead since" (the month it became dead
    stock), EXPIRY, SUPPLIER, Category filled in from ``notes``, and
    "Needs notes": "Yes" for items with nothing noted yet — the ones to
    fill in — also highlighted yellow."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    columns = _table_columns(summary.meta.trailing_days) + [("days_since_activity", "Days dead")]
    rows = sorted(_round_records(summary.dead_stock), key=lambda r: -(r.get("value") or 0))
    dead_since = _dead_since(summary, dead_stock_days)

    wb = Workbook()
    ws = wb.active
    ws.title = "Dead Stock"
    headers = (
        [label for _, label in columns]
        + [DEAD_SINCE_HEADER]
        + list(NOTE_HEADERS.values())
        + [NEEDS_NOTES_HEADER]
    )
    ws.append(headers)
    since_col = len(columns) + 1
    expiry_col = since_col + 1
    new_fill = PatternFill("solid", fgColor="FFF2CC")
    for r in rows:
        note = notes.get(r["sku"])
        values = []
        for key, _ in columns:
            v = r.get(key)
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                v = None
            values.append("" if key == "brand" and v is None else v)
        since, only_bound = dead_since(r["days_since_activity"])
        values += [
            since,
            _expiry_cell(note["expiry"]) if note else None,
            note["supplier"] if note else None,
            note["category"] if note else None,
            None if note is not None else "Yes",
        ]
        ws.append(values)
        # A real date either way, so it sorts and Excel's filter groups it
        # by year and month; only the wording says it's a bound.
        ws.cell(row=ws.max_row, column=since_col).number_format = (
            '"by "mmm yyyy' if only_bound else "mmm yyyy"
        )
        if note is None:
            for c in ws[ws.max_row]:
                c.fill = new_fill

    for c in ws[1]:
        c.font = Font(bold=True)
    value_col = [k for k, _ in columns].index("value") + 1
    for row in ws.iter_rows(min_row=2):
        row[expiry_col - 1].number_format = "mmm-yy"  # how the staff write them
        row[value_col - 1].number_format = "#,##0.00"
    for col_cells in ws.iter_cols():
        length = max((len(str(c.value)) for c in col_cells if c.value is not None), default=8)
        ws.column_dimensions[col_cells[0].column_letter].width = min(length + 2, 40)
    for col, width in ((since_col, 13), (expiry_col, 10)):
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = width
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
