"""SQLite storage for imported stock statements.

Each import (one .xls upload) becomes a "report": a period (start/end date)
plus one row per SKU active in that period. Reports accumulate over time —
one per month, going forward — so the app can compute a current snapshot
(latest report) and trailing sales trends (recent reports) without re-parsing
old .xls files.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TypedDict

import pandas as pd

from . import analysis
from .analysis import Settings
from .identity import CodeLookup
from .parser import ReportMeta

DEFAULT_DB_PATH = "db/inventory.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT,
    location TEXT,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    period_days INTEGER NOT NULL,
    source_filename TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (period_start, period_end)
);

-- Speeds up the overlap query (find_overlapping_reports) and list_reports'
-- ORDER BY period_end as this table grows from tens of rows (monthly
-- cadence) to hundreds/thousands (daily). A plain index, unlike the unique
-- one on stock_entries, can't fail against existing data, so it doesn't
-- need the _migrate()-time dance — safe straight in SCHEMA.
CREATE INDEX IF NOT EXISTS idx_reports_period_end ON reports(period_end);

CREATE TABLE IF NOT EXISTS stock_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    brand TEXT,
    sku TEXT NOT NULL,
    opening_stock REAL NOT NULL,
    purchase REAL NOT NULL,
    purchase_free REAL NOT NULL,
    other_receipt REAL NOT NULL,
    sales REAL NOT NULL,
    sales_free REAL NOT NULL,
    other_issue REAL NOT NULL,
    closing_stock REAL NOT NULL,
    value REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entries_report ON stock_entries(report_id);
CREATE INDEX IF NOT EXISTS idx_entries_sku ON stock_entries(brand, sku);

-- Tracks every file a folder sync has looked at, so an unchanged file can be
-- skipped without re-parsing it on the next refresh.
CREATE TABLE IF NOT EXISTS watched_files (
    filename TEXT PRIMARY KEY,
    filesize INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    report_id INTEGER REFERENCES reports(id) ON DELETE SET NULL,
    status TEXT NOT NULL,
    detail TEXT,
    checked_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Single-row table (id is always 1) holding the user-configurable status
-- thresholds. Lazily created — no row exists until the first save from the
-- Settings page, at which point get_settings() falls back to the analysis
-- module's hardcoded defaults.
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    low_stock_days INTEGER NOT NULL,
    overstock_days INTEGER NOT NULL,
    trailing_days_target INTEGER NOT NULL,
    dead_stock_days INTEGER NOT NULL,
    value_tier_a_pct INTEGER NOT NULL DEFAULT 70,
    value_tier_b_pct INTEGER NOT NULL DEFAULT 90,
    -- Monotonic counter, not just a timestamp: datetime('now') is only
    -- second-resolution, so two saves within the same second wouldn't
    -- otherwise be distinguishable — which matters because this feeds the
    -- webapp's cache-invalidation fingerprint (see webapp.get_current_data).
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- The POS system's master item list: a stable internal `code` per item,
-- mapped to its *current* product name/brand/HSN. Names in the monthly
-- stock statements drift over time (renames, re-labeling); this table has
-- no shared key with those statements, so it can't auto-fix a rename, but
-- it can flag a currently-stocked SKU name that no longer matches anything
-- here at all. Whole-table replace on every import (see import_item_catalog)
-- since there's only ever one "current" catalog, not one per period.
--
-- packing/mrp/by_rate/tax_pct/hsn are captured field-for-field from the POS
-- export but currently write-only — no query reads them back out yet. Kept
-- deliberately, not dropped: retained source data for a plausible
-- near-future feature (e.g. margin/price/pack-size checks on the SKU detail
-- page) rather than accidental cruft.
CREATE TABLE IF NOT EXISTS item_catalog (
    code TEXT PRIMARY KEY,
    brand TEXT,
    product_name TEXT NOT NULL,
    packing TEXT,
    mrp REAL,
    by_rate REAL,
    tax_pct REAL,
    hsn TEXT,
    long_name TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_item_catalog_product ON item_catalog(product_name);

-- A code-anchored rename: item_catalog has no history of its own (it's a
-- full replace on every import), so whenever a re-import finds an existing
-- code now carrying a different name, that transition is logged here before
-- the old value is lost. Same code = definitely the same item, so this is
-- used to pair off a "vanished" and "new" SKU name in find_sku_churn without
-- guessing from text similarity. Append-only — a rename detected months ago
-- should still resolve churn today.
CREATE TABLE IF NOT EXISTS item_name_changes (
    code TEXT NOT NULL,
    old_name TEXT NOT NULL,
    new_name TEXT NOT NULL,
    detected_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_item_name_changes_old ON item_name_changes(old_name);

-- A person's call on whether two stock-statement names are the same item
-- (see identity.py): "merge" approves a suggested rename, "separate" rejects
-- one or undoes an automatic merge. Stored so a long review list can be
-- worked through over several days. Changing a decision is a delete +
-- insert, never an UPDATE, so (COUNT(*), MAX(id)) changes on every edit —
-- that pair is the webapp cache's fingerprint for this table. Added later
-- than the rest of the schema; nothing else references it, so code from
-- before it existed simply ignores it.
-- The current item list's own "as on" date, from its banner (the parser
-- reads it; item_catalog itself only knows when rows were imported). One
-- row, replaced by every successful item-list upload — NULL when that file
-- had no date, so an older upload's date can't linger. Used to remind
-- people when the item list is older than the latest stock statement.
CREATE TABLE IF NOT EXISTS item_catalog_info (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    as_of TEXT,
    recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sku_merge_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    old_name TEXT NOT NULL,
    new_name TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('merge', 'separate')),
    decided_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (old_name, new_name)
);

-- The pharmacy staff's own notes on an item, filled in on a downloaded
-- Dead stock list and uploaded back (see item_notes.py): its expiry date,
-- the supplier it goes back to, and its category. One row per item, under
-- the name it went by when its notes were last uploaded (save_item_notes
-- folds its other names in), and matched to the item through the name
-- grouping when read, so a later rename doesn't lose the note. Rows
-- with every note blank aren't stored: an item with no note is what the
-- download marks "Needs notes". upload_seq orders uploads (later wins).
-- Nothing else reads this table, so code from before it existed simply
-- ignores it.
CREATE TABLE IF NOT EXISTS item_notes (
    sku TEXT PRIMARY KEY,
    expiry TEXT,
    supplier TEXT,
    category TEXT,
    upload_seq INTEGER NOT NULL,
    source_file TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns to tables that already existed before they gained new
    columns — "CREATE TABLE IF NOT EXISTS" is a no-op against a database
    that already has the table, so a new NOT NULL column with a DEFAULT
    needs an explicit ALTER TABLE for anyone upgrading from an older schema.
    """
    existing = {row[1] for row in conn.execute("PRAGMA table_info(settings)")}
    if "value_tier_a_pct" not in existing:
        conn.execute("ALTER TABLE settings ADD COLUMN value_tier_a_pct INTEGER NOT NULL DEFAULT 70")
    if "value_tier_b_pct" not in existing:
        conn.execute("ALTER TABLE settings ADD COLUMN value_tier_b_pct INTEGER NOT NULL DEFAULT 90")

    # Once the unique index exists, duplicates can't, so the dedupe scan is
    # skipped: it read every stock_entries row on every connect() (~26 ms of
    # ~28 ms at 255k rows, growing with every report) to find nothing.
    has_unique_index = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_entries_report_sku'"
    ).fetchone()
    if not has_unique_index:
        _dedupe_stock_entries(conn)
    # A backstop, not the primary defense — parser.py now aggregates
    # duplicate SKU rows within one report before they're ever inserted, so
    # this should never actually reject anything going forward. But adding
    # a plain CREATE UNIQUE INDEX straight into SCHEMA would run before this
    # function on every connect() and fail outright on any database that
    # already had duplicates from before that fix existed — hence the
    # dedupe pass immediately above, and creating the index here instead.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_report_sku ON stock_entries(report_id, sku)"
    )


_STOCK_ENTRY_NUMERIC_COLS = [
    "opening_stock",
    "purchase",
    "purchase_free",
    "other_receipt",
    "sales",
    "sales_free",
    "other_issue",
    "closing_stock",
    "value",
]


def _dedupe_stock_entries(conn: sqlite3.Connection) -> None:
    """Collapse any pre-existing (report_id, sku) duplicates by summing
    their numeric columns — the same rule parser.py now applies before
    import, applied here once for any database that predates that fix, so
    the UNIQUE index below can actually be created.
    """
    has_dupes = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM stock_entries GROUP BY report_id, sku HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    if not has_dupes:
        return
    df = pd.read_sql("SELECT * FROM stock_entries", conn)
    deduped = df.groupby(["report_id", "sku"], as_index=False).agg(
        {"brand": "first", **{col: "sum" for col in _STOCK_ENTRY_NUMERIC_COLS}}
    )
    conn.execute("DELETE FROM stock_entries")
    _insert_frame(
        conn, "stock_entries", deduped[["report_id", "brand", "sku"] + _STOCK_ENTRY_NUMERIC_COLS]
    )


def _insert_frame(conn: sqlite3.Connection, table: str, df: pd.DataFrame) -> None:
    """Append every row of `df` to `table` inside the caller's transaction.

    Not DataFrame.to_sql: on a plain sqlite3 connection pandas wraps the
    insert in its own transaction and *commits the whole connection* when
    it finishes — everything the caller did before it (a DELETE, another
    table's insert) became permanent mid-operation, so a later failure
    couldn't be rolled back. executemany leaves committing to the caller.
    Missing values (NaN/None) are stored as NULL, as to_sql did.
    """
    cols = list(df.columns)
    placeholders = ", ".join("?" * len(cols))
    rows = (
        tuple(None if isinstance(v, float) and math.isnan(v) else v for v in row)
        for row in df.itertuples(index=False, name=None)
    )
    conn.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})", rows)


CONNECT_TIMEOUT_SECONDS = 20.0


@contextmanager
def connect(db_path: str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # sqlite3.connect's own default timeout (5s) is how long it silently
    # retries before raising "database is locked" — the only real defense
    # this app has against two overlapping writers (a browser upload landing
    # while a refresh is mid-import, two browser tabs, antivirus/backup
    # software holding a read lock on the file). 5s is tight for a
    # multi-thousand-row import; a generous but still-bounded timeout here
    # (SQLite's own retry loop, not custom code) turns a plausible collision
    # into "briefly slower" instead of a 500, without the added complexity
    # (and, on a folder that may be OneDrive-synced — see the WinError 5
    # writeup above — the added risk) of switching journal modes.
    conn = sqlite3.connect(path, timeout=CONNECT_TIMEOUT_SECONDS)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


@dataclass
class ImportResult:
    report_id: int
    period_start: date
    period_end: date
    sku_count: int
    replaced: bool
    superseded_report_ids: list[int] = field(default_factory=list)


def period_exists(conn: sqlite3.Connection, meta: ReportMeta) -> int | None:
    row = conn.execute(
        "SELECT id FROM reports WHERE period_start = ? AND period_end = ?",
        (meta.period_start.isoformat(), meta.period_end.isoformat()),
    ).fetchone()
    return row[0] if row else None


def get_report(conn: sqlite3.Connection, report_id: int) -> sqlite3.Row | None:
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id, company, location, period_start, period_end, period_days, source_filename, "
        "(SELECT COUNT(*) FROM stock_entries e WHERE e.report_id = r.id) AS sku_count "
        "FROM reports r WHERE id = ?",
        (report_id,),
    ).fetchone()
    conn.row_factory = None
    return row


def find_reused_filename_conflict(
    conn: sqlite3.Connection, known: sqlite3.Row | None, meta: ReportMeta
) -> sqlite3.Row | None:
    """If `known` (a watched_files row for this filename) points at a report
    whose period doesn't match `meta`'s, return that stale report — the
    filename now represents a different period than it used to, without the
    old report being removed first. Returns None if there's no such
    conflict. Shared by sync.py's folder scan and webapp.py's direct
    upload — both need this same check, they just handle a real conflict
    differently (log-and-skip vs. an immediate HTTP error).

    A period that *overlaps* the old one (rather than being unrelated to it)
    isn't treated as a conflict here, even though it's still technically a
    different period — that's the normal daily-cadence shape (the same
    source file re-exported under the same filename, its date range simply
    grown to include more recent days, e.g. Aug 1-17 then Aug 1-21). Blocking
    that would defeat find_overlapping_reports/import_report's own
    auto-replace handling for exactly that case. This check exists for the
    other case: a filename reused for a genuinely unrelated period (e.g. a
    wrong file saved over an old one), which overlap can't distinguish from
    on its own.
    """
    if known is None or known["report_id"] is None:
        return None
    old_report = get_report(conn, known["report_id"])
    if old_report is None:
        return None
    if (
        old_report["period_start"] == meta.period_start.isoformat()
        and old_report["period_end"] == meta.period_end.isoformat()
    ):
        return None
    overlaps = (
        old_report["period_start"] <= meta.period_end.isoformat()
        and old_report["period_end"] >= meta.period_start.isoformat()
    )
    if overlaps:
        return None
    return old_report


def delete_report(conn: sqlite3.Connection, report_id: int) -> bool:
    """Delete a report and its stock entries. Also forgets any watched_files
    fingerprint pointing at it, so a refresh will re-import the source file
    (rather than skip it as "unchanged") if it's still sitting in uploads/.
    """
    conn.execute("DELETE FROM watched_files WHERE report_id = ?", (report_id,))
    cur = conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
    return cur.rowcount > 0


def find_overlapping_reports(conn: sqlite3.Connection, meta: ReportMeta) -> list[int]:
    """Reports whose date range overlaps the new one — a genuinely different
    scenario from period_exists's exact match (handled separately via
    replace), and excluded from this query's results so the two mechanisms
    never double-handle the same report.

    Every report this returns gets deleted and replaced by the new upload,
    however the overlap is shaped — no partial-overlap case is rejected.
    Overlaps aren't expected in normal use (reports are meant to cover
    disjoint periods), but when one does happen the newest upload is always
    treated as correct: simpler for daily-cadence uploads than asking
    someone to manually reconcile which side of a disputed date range is
    right, at the cost of trusting whichever file was imported most
    recently to actually be the accurate one.
    """
    rows = conn.execute(
        "SELECT id FROM reports "
        "WHERE period_start <= ? AND period_end >= ? AND NOT (period_start = ? AND period_end = ?)",
        (
            meta.period_end.isoformat(),
            meta.period_start.isoformat(),
            meta.period_start.isoformat(),
            meta.period_end.isoformat(),
        ),
    ).fetchall()
    return [r[0] for r in rows]


def import_report(
    conn: sqlite3.Connection,
    df: pd.DataFrame,
    meta: ReportMeta,
    source_filename: str,
    replace: bool = False,
) -> ImportResult:
    if not meta.period_start or not meta.period_end:
        raise ValueError(
            "Could not read a reporting period from this file — expected a "
            "'Stock Statement from DD/Mon/YYYY to DD/Mon/YYYY' banner row."
        )
    if df.empty:
        raise ValueError(
            "No SKU rows could be read from this file — it may not be a stock statement export."
        )

    existing_id = period_exists(conn, meta)
    replaced = False
    if existing_id is not None:
        if not replace:
            raise ValueError(
                f"A report for {meta.period_start} to {meta.period_end} is already "
                f"imported (id={existing_id}). Pass --replace to overwrite it."
            )
        # delete_report, not a raw DELETE: it also clears the watched_files
        # fingerprint(s) pointing at the old report. A raw DELETE left them
        # behind with report_id set to NULL (ON DELETE SET NULL) but status
        # still "imported" — a file that no longer backs any report, yet is
        # skipped as unchanged on every rescan.
        delete_report(conn, existing_id)
        replaced = True

    overlapping_ids = find_overlapping_reports(conn, meta)
    for report_id in overlapping_ids:
        # Not a raw DELETE — this may be a different source file than the
        # overlapping report's own, so its watched_files fingerprint (if any)
        # needs clearing too, or a future rescan would find a report_id that
        # no longer exists.
        delete_report(conn, report_id)
        replaced = True

    cur = conn.execute(
        "INSERT INTO reports (company, location, period_start, period_end, period_days, source_filename) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            meta.company,
            meta.location,
            meta.period_start.isoformat(),
            meta.period_end.isoformat(),
            meta.period_days,
            source_filename,
        ),
    )
    report_id = cur.lastrowid

    rows = df.copy()
    rows.insert(0, "report_id", report_id)
    cols = [
        "report_id",
        "brand",
        "sku",
        "opening_stock",
        "purchase",
        "purchase_free",
        "other_receipt",
        "sales",
        "sales_free",
        "other_issue",
        "closing_stock",
        "value",
    ]
    _insert_frame(conn, "stock_entries", rows[cols])

    return ImportResult(
        report_id, meta.period_start, meta.period_end, len(df), replaced, overlapping_ids
    )


def list_reports(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql(
        "SELECT id, company, location, period_start, period_end, period_days, "
        "source_filename, imported_at, "
        "(SELECT COUNT(*) FROM stock_entries e WHERE e.report_id = r.id) AS sku_count "
        "FROM reports r ORDER BY period_end",
        conn,
        parse_dates=["period_start", "period_end"],
    )


def _with_report_columns(conn: sqlite3.Connection, entries: pd.DataFrame) -> pd.DataFrame:
    """Add each row's report period/company/location, looked up from the
    (small) reports table. Not a SQL JOIN: that repeated the same handful of
    date and name strings on every one of 255k rows, then parsed 510k date
    strings back into dates — ~40% of the load time. Here each report's
    dates are parsed once. Rows whose report is gone (can't happen under the
    foreign key) are dropped, as the inner join did."""
    reports = pd.read_sql(
        "SELECT id, period_start, period_end, period_days FROM reports",
        conn,
        parse_dates=["period_start", "period_end"],
    ).set_index("id")
    entries = entries[entries["report_id"].isin(reports.index)].reset_index(drop=True)
    report_ids = entries["report_id"].to_numpy()
    per_row = reports.reindex(report_ids)
    for col in ("period_start", "period_end", "period_days"):
        entries[col] = per_row[col].to_numpy()
    # The text columns from plain Python values (None for a blank), so
    # pandas infers their type exactly as read_sql did for the join —
    # a column that's blank on every row stays None, not NaN.
    text = {
        rid: (company, location)
        for rid, company, location in conn.execute("SELECT id, company, location FROM reports")
    }
    ids = report_ids.tolist()
    entries["company"] = pd.Series([text[i][0] for i in ids], dtype=None)
    entries["location"] = pd.Series([text[i][1] for i in ids], dtype=None)
    return entries


def load_all_entries(conn: sqlite3.Connection) -> pd.DataFrame:
    """All stock entries across every imported report, joined with report period info.

    Deliberately unordered: SQLite has to build and sort a full temp result set
    to satisfy an ORDER BY over millions of rows, which gets expensive as years
    of history pile up — and every caller (analysis.py) already filters/groups
    or does its own explicit .sort_values() on whatever subset it cares about,
    so nothing here actually depends on row order coming back from SQL.

    Unbounded — scans every row of every report ever imported. Fine at
    monthly cadence; under daily-cadence uploads this grows ~30x faster per
    unit of calendar time, so webapp.py's cache prefers extending a
    previously-cached frame with just the new reports (see
    load_entries_for_reports) over calling this on every cache miss, falling
    back to a full call here only when something was actually removed.
    """
    return _with_report_columns(conn, pd.read_sql("SELECT * FROM stock_entries", conn))


def get_report_ids(conn: sqlite3.Connection) -> set[int]:
    """Every report id currently in the database — cheap (reports stays a
    small table even under daily cadence), used by webapp.py's cache to
    decide whether it can extend what it already has or needs a full reload.
    """
    return {r[0] for r in conn.execute("SELECT id FROM reports").fetchall()}


def load_entries_for_reports(conn: sqlite3.Connection, report_ids) -> pd.DataFrame:
    """Same shape as load_all_entries, scoped to just the given report ids —
    for extending an already-cached frame with only the reports that are
    new since it was built, instead of re-fetching all of history.
    """
    ids = list(report_ids)
    placeholders = ",".join("?" * len(ids))
    entries = pd.read_sql(
        f"SELECT * FROM stock_entries WHERE report_id IN ({placeholders or 'NULL'})",
        conn,
        params=ids,
    )
    return _with_report_columns(conn, entries)


def has_data(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT COUNT(*) FROM reports").fetchone()
    return bool(row and row[0] > 0)


def get_watched_file(conn: sqlite3.Connection, filename: str) -> sqlite3.Row | None:
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM watched_files WHERE filename = ?", (filename,)).fetchone()
    conn.row_factory = None
    return row


def upsert_watched_file(
    conn: sqlite3.Connection,
    filename: str,
    filesize: int,
    mtime: int,
    report_id: int | None,
    status: str,
    detail: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO watched_files (filename, filesize, mtime, report_id, status, detail, checked_at) "
        "VALUES (?, ?, ?, ?, ?, ?, datetime('now')) "
        "ON CONFLICT(filename) DO UPDATE SET "
        "filesize=excluded.filesize, mtime=excluded.mtime, report_id=excluded.report_id, "
        "status=excluded.status, detail=excluded.detail, checked_at=excluded.checked_at",
        (filename, filesize, mtime, report_id, status, detail),
    )


def find_newer_overlapping_source(
    conn: sqlite3.Connection, meta: ReportMeta, mtime: int, filename: str | None = None
) -> sqlite3.Row | None:
    """The already-imported report that overlaps `meta` (exact-period
    matches excluded, same as find_overlapping_reports) and came from a
    file saved more recently than `mtime` — or None if there's no such
    report. Returns the report's period alongside its source file's
    watched_files fingerprint (filename, mtime).

    Used by sync_folder to apply "the newest upload wins" (see
    find_overlapping_reports) by when each file was actually *saved*, not
    by the order a folder scan happens to reach them in. Without this, two
    overlapping files sitting in uploads/ — e.g. a mid-month partial
    export next to the full month — would each delete the other's report
    on every rescan, and whichever sorted last alphabetically would end up
    as "the" report for that period regardless of which was newer.

    A report with no imported watched_files fingerprint (e.g. one imported
    via the CLI's `import` from outside uploads/) has no saved-at time to
    compare against, so it never counts as newer here — the scan's file
    replaces it, exactly as before this check existed.

    Two files saved in the same second (copied or unzipped together, or
    synced down by OneDrive/Google Drive) have equal mtimes, so "newer"
    alone can't pick one: each replaced the other in turn and every rescan
    re-imported both. A tie goes to the report ending later, then the one
    covering more days, then the filename sorting first — any fixed rule
    works, as long as both files agree on the same winner. `filename` (this
    file's own name) keeps a file from being superseded by its own older
    report.
    """
    end, start = meta.period_end.isoformat(), meta.period_start.isoformat()
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT r.id AS report_id, r.period_start, r.period_end, w.filename, w.mtime "
        "FROM reports r JOIN watched_files w ON w.report_id = r.id AND w.status = 'imported' "
        "WHERE r.period_start <= ? AND r.period_end >= ? AND NOT (r.period_start = ? AND r.period_end = ?) "
        "AND w.filename IS NOT ? "
        "AND (w.mtime > ? OR (w.mtime = ? AND ("
        "  r.period_end > ? OR (r.period_end = ? AND (r.period_start < ? "
        "  OR (r.period_start = ? AND w.filename < ?)))))) "
        "ORDER BY w.mtime DESC, r.period_end DESC, r.period_start ASC, w.filename ASC LIMIT 1",
        (end, start, start, end, filename, mtime, mtime, end, end, start, start, filename or ""),
    ).fetchone()
    conn.row_factory = None
    return row


def list_watched_files_problems(conn: sqlite3.Connection, limit: int = 20) -> pd.DataFrame:
    """Files from the last scan(s) that were rejected rather than imported.
    The item list (status "item_list", see sync.py) isn't a rejection."""
    return pd.read_sql(
        "SELECT * FROM watched_files WHERE status NOT IN ('imported', 'item_list') "
        "ORDER BY checked_at DESC LIMIT ?",
        conn,
        params=(limit,),
    )


def last_refresh_time(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(checked_at) FROM watched_files").fetchone()
    return row[0] if row else None


DEFAULT_SETTINGS = {
    "low_stock_days": analysis.LOW_STOCK_DAYS,
    "overstock_days": analysis.OVERSTOCK_DAYS,
    "trailing_days_target": analysis.TRAILING_DAYS_TARGET,
    "dead_stock_days": analysis.DEAD_STOCK_DAYS,
    "value_tier_a_pct": analysis.VALUE_TIER_A_PCT,
    "value_tier_b_pct": analysis.VALUE_TIER_B_PCT,
}


def get_settings(conn: sqlite3.Connection) -> Settings:
    """Persisted status thresholds, or the built-in defaults if never saved."""
    row = conn.execute(
        "SELECT low_stock_days, overstock_days, trailing_days_target, dead_stock_days, "
        "value_tier_a_pct, value_tier_b_pct, version, updated_at "
        "FROM settings WHERE id = 1"
    ).fetchone()
    if row is None:
        return {**DEFAULT_SETTINGS, "version": 0, "updated_at": None}
    keys = [
        "low_stock_days",
        "overstock_days",
        "trailing_days_target",
        "dead_stock_days",
        "value_tier_a_pct",
        "value_tier_b_pct",
        "version",
        "updated_at",
    ]
    return dict(zip(keys, row))


def upsert_settings(
    conn: sqlite3.Connection,
    low_stock_days: int,
    overstock_days: int,
    trailing_days_target: int,
    dead_stock_days: int,
    value_tier_a_pct: int,
    value_tier_b_pct: int,
) -> Settings:
    conn.execute(
        "INSERT INTO settings (id, low_stock_days, overstock_days, trailing_days_target, dead_stock_days, "
        "value_tier_a_pct, value_tier_b_pct, version, updated_at) "
        "VALUES (1, ?, ?, ?, ?, ?, ?, 1, datetime('now')) "
        "ON CONFLICT(id) DO UPDATE SET "
        "low_stock_days=excluded.low_stock_days, overstock_days=excluded.overstock_days, "
        "trailing_days_target=excluded.trailing_days_target, dead_stock_days=excluded.dead_stock_days, "
        "value_tier_a_pct=excluded.value_tier_a_pct, value_tier_b_pct=excluded.value_tier_b_pct, "
        "version=settings.version + 1, updated_at=excluded.updated_at",
        (
            low_stock_days,
            overstock_days,
            trailing_days_target,
            dead_stock_days,
            value_tier_a_pct,
            value_tier_b_pct,
        ),
    )
    return get_settings(conn)


def import_item_catalog(conn: sqlite3.Connection, df: pd.DataFrame) -> int:
    """Replace the whole item_catalog with `df` (one row per code). There's
    only ever one "current" catalog — unlike reports, which each represent a
    distinct period and accumulate — so every import is a full replace, not
    an accumulation.

    Before replacing, diff the incoming rows against what's stored for each
    code: a code that already existed but now carries a different
    product_name/long_name just got renamed in the POS system, and that
    transition is logged to item_name_changes — otherwise the old name is
    gone the moment this DELETE runs, with nothing left to pair it against.
    """
    previous = pd.read_sql("SELECT code, product_name, long_name FROM item_catalog", conn)
    prev_names = {
        row.code: (row.product_name, row.long_name) for row in previous.itertuples(index=False)
    }

    count = _replace_item_catalog_table(conn, df)

    # `long_name` is optional — a blank cell comes through as float NaN, not
    # None (both straight from a freshly parsed .xlsx and after a round trip
    # through the DB, depending on pandas' dtype inference). A plain
    # truthiness check doesn't catch that: bool(float('nan')) is True in
    # Python, so a blank slips through as if it were a real name and ends up
    # in item_name_changes, whose old_name/new_name are NOT NULL — the NaN
    # becomes a real SQL NULL the moment it's bound as a query parameter,
    # and the insert blows up. isinstance(..., str) is the actual "is this a
    # real name" check; a non-empty one at that, since parser.py can also
    # hand back "" for a genuinely blank text cell.
    def _real_name(value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    changes = []
    for row in df.itertuples(index=False):
        prev = prev_names.get(row.code)
        if prev is None:
            continue
        old_product, old_long = prev
        old_product = _real_name(old_product)
        old_long = _real_name(old_long)
        new_product = _real_name(row.product_name)
        new_long = _real_name(row.long_name)
        if old_product and new_product and old_product != new_product:
            changes.append((row.code, old_product, new_product))
        if old_long and new_long and old_long != new_long and old_long != old_product:
            changes.append((row.code, old_long, new_long))
    if changes:
        conn.executemany(
            "INSERT INTO item_name_changes (code, old_name, new_name) VALUES (?, ?, ?)",
            changes,
        )
    return count


ITEM_CATALOG_COLUMNS = [
    "code",
    "brand",
    "product_name",
    "packing",
    "mrp",
    "by_rate",
    "tax_pct",
    "hsn",
    "long_name",
]


def _replace_item_catalog_table(conn: sqlite3.Connection, df: pd.DataFrame) -> int:
    conn.execute("DELETE FROM item_catalog")
    _insert_frame(conn, "item_catalog", df[ITEM_CATALOG_COLUMNS])
    return len(df)


def get_item_catalog_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """The full current catalog, in the shape import_item_catalog/
    rollback_item_catalog expect — used to snapshot the catalog before an
    upload, so a failure partway through can be rolled back to it.
    """
    return pd.read_sql(f"SELECT {', '.join(ITEM_CATALOG_COLUMNS)} FROM item_catalog", conn)


def get_item_name_changes_watermark(conn: sqlite3.Connection) -> int:
    """The highest item_name_changes rowid that exists right now — snapshot
    this immediately before an import_item_catalog call (alongside
    get_item_catalog_df) so a rollback can identify exactly the alias rows
    *that import* added, without touching any real rename history a prior,
    successful import already committed.
    """
    row = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM item_name_changes").fetchone()
    return row[0]


def rollback_item_catalog(
    conn: sqlite3.Connection, catalog_snapshot: pd.DataFrame, item_name_changes_watermark: int
) -> int:
    """Undo an import_item_catalog call that committed to the DB but whose
    file write afterward failed: restores the catalog table to its
    pre-import snapshot, and deletes any item_name_changes rows that import
    added (rowid > item_name_changes_watermark). Without the second part, a
    rename recorded by the failed import would linger in item_name_changes
    forever — the code/name transition never actually took effect (the
    catalog itself was rolled back), so find_sku_churn pairing a future
    vanished/new SKU off of it would be pairing off a rename that never
    happened.
    """
    conn.execute("DELETE FROM item_name_changes WHERE rowid > ?", (item_name_changes_watermark,))
    return _replace_item_catalog_table(conn, catalog_snapshot)


def get_merge_decisions(conn: sqlite3.Connection) -> pd.DataFrame:
    """Every stored same-item decision (see identity.resolve), oldest first."""
    return pd.read_sql(
        "SELECT old_name, new_name, decision, decided_at FROM sku_merge_decisions ORDER BY id",
        conn,
    )


def set_merge_decision(
    conn: sqlite3.Connection, old_name: str, new_name: str, decision: str
) -> None:
    """Record (or replace) the decision for one pair of names. Delete then
    insert rather than upsert, so the row gets a fresh id — see the table's
    comment on why that matters for the cache."""
    clear_merge_decision(conn, old_name, new_name)
    conn.execute(
        "INSERT INTO sku_merge_decisions (old_name, new_name, decision) VALUES (?, ?, ?)",
        (old_name, new_name, decision),
    )


def clear_merge_decision(conn: sqlite3.Connection, old_name: str, new_name: str) -> bool:
    """Undo: forget the decision for this pair (in either order), so the
    pair goes back to whatever the automatic rules say."""
    cur = conn.execute(
        "DELETE FROM sku_merge_decisions WHERE (old_name = ? AND new_name = ?) "
        "OR (old_name = ? AND new_name = ?)",
        (old_name, new_name, new_name, old_name),
    )
    return cur.rowcount > 0


NOTE_FIELDS = ("expiry", "supplier", "category")


def save_item_notes(
    conn: sqlite3.Connection,
    rows: list[dict],
    source_file: str,
    display_name: dict[str, str] | None = None,
) -> None:
    """Store one uploaded notes file's rows ({"sku", "expiry", "supplier",
    "category"}, blanks as None). A blank cell never erases a note already
    stored: a later sheet that happens to leave a column empty (or drops
    it) keeps what earlier months recorded, and a row with nothing noted
    isn't stored at all.

    ``display_name`` (the name grouping) folds every stored name of an item
    into one row under the name it goes by now. Otherwise an old name noted
    in August and mentioned again later with one field filled would carry
    its August values for the other fields into a newer upload, outranking
    what had since been noted under the new name.
    """
    rows = [r for r in rows if any(r.get(k) for k in NOTE_FIELDS)]
    if not rows:
        return
    names = display_name or {}

    def item(sku: str) -> str:
        return names.get(sku, sku)

    current: dict[str, dict] = {}  # item -> its notes so far, newest field winning
    stored_as: dict[str, list[str]] = {}  # item -> the names its rows are stored under
    for rec in get_item_notes(conn).to_dict(orient="records"):
        key = item(rec["sku"])
        notes = current.setdefault(key, dict.fromkeys(NOTE_FIELDS))
        for f in NOTE_FIELDS:
            if rec[f] is not None and rec[f] == rec[f]:  # not NULL/NaN
                notes[f] = rec[f]
        stored_as.setdefault(key, []).append(rec["sku"])

    seq = conn.execute("SELECT COALESCE(MAX(upload_seq), 0) + 1 FROM item_notes").fetchone()[0]
    for r in rows:
        key = item(r["sku"])
        notes = current.setdefault(key, dict.fromkeys(NOTE_FIELDS))
        for f in NOTE_FIELDS:
            if r.get(f):
                notes[f] = r[f]
        conn.executemany(
            "DELETE FROM item_notes WHERE sku = ?", [(n,) for n in stored_as.get(key, [])]
        )
        conn.execute(
            "INSERT OR REPLACE INTO item_notes "
            "(sku, expiry, supplier, category, upload_seq, source_file) VALUES (?, ?, ?, ?, ?, ?)",
            (key, notes["expiry"], notes["supplier"], notes["category"], seq, source_file),
        )
        stored_as[key] = [key]


def get_item_notes(conn: sqlite3.Connection) -> pd.DataFrame:
    """Every stored note row, oldest upload first."""
    return pd.read_sql(
        "SELECT sku, expiry, supplier, category, upload_seq FROM item_notes "
        "ORDER BY upload_seq, rowid",
        conn,
    )


def identity_fingerprint(conn: sqlite3.Connection) -> tuple:
    """Changes whenever anything identity.resolve depends on (besides the
    reports themselves) changes: the item list, its rename log, or a
    stored decision."""
    return conn.execute(
        "SELECT (SELECT COUNT(*) FROM item_catalog), "
        "(SELECT COALESCE(MAX(imported_at), '') FROM item_catalog), "
        "(SELECT COUNT(*) FROM item_name_changes), "
        "(SELECT COUNT(*) FROM sku_merge_decisions), "
        "(SELECT COALESCE(MAX(id), 0) FROM sku_merge_decisions)"
    ).fetchone()


def load_identity_inputs(conn: sqlite3.Connection):
    """(CodeLookup, decisions) for identity.resolve, from this database."""
    catalog = pd.read_sql("SELECT code, product_name, long_name FROM item_catalog", conn)
    log = pd.read_sql("SELECT code, old_name, new_name FROM item_name_changes", conn)
    return CodeLookup(catalog, log), get_merge_decisions(conn)


def get_name_change_map(conn: sqlite3.Connection) -> dict[str, str]:
    """old_name -> latest known new_name, from every code-anchored rename an
    item_catalog re-import has ever detected. Used by find_sku_churn to pair
    a vanished/new SKU name without guessing from text similarity.
    """
    rows = conn.execute(
        "SELECT old_name, new_name FROM item_name_changes ORDER BY rowid ASC"
    ).fetchall()
    mapping: dict[str, str] = {}
    for old_name, new_name in rows:
        mapping[old_name] = new_name
    # A pair someone marked "separate" on the Review page isn't a rename,
    # even if the item list once moved a code from one name to the other —
    # their decision overrides codes everywhere else (identity.resolve), so
    # "likely renames" mustn't keep suggesting it.
    separate = {
        frozenset(pair)
        for pair in conn.execute(
            "SELECT old_name, new_name FROM sku_merge_decisions WHERE decision = 'separate'"
        )
    }
    return {o: n for o, n in mapping.items() if frozenset((o, n)) not in separate}


class CatalogMeta(TypedDict):
    imported_at: str
    item_count: int
    as_of: str  # ISO date: the list's own date, or its upload date if the file had none
    as_of_from_file: bool


def get_item_catalog_meta(conn: sqlite3.Connection) -> CatalogMeta | None:
    """When the catalog was last imported and how many items it has, or None
    if nothing has been imported yet.
    """
    row = conn.execute("SELECT MAX(imported_at), COUNT(*) FROM item_catalog").fetchone()
    if row is None or row[1] == 0:
        return None
    info = conn.execute("SELECT as_of FROM item_catalog_info WHERE id = 1").fetchone()
    as_of = info[0] if info and info[0] else None
    return {
        "imported_at": row[0],
        "item_count": row[1],
        # Lists uploaded before the date was recorded (or whose banner had
        # none) fall back to the day they were uploaded.
        "as_of": as_of or str(row[0])[:10],
        "as_of_from_file": as_of is not None,
    }


def set_item_catalog_as_of(conn: sqlite3.Connection, as_of: date | None) -> None:
    """Record the just-imported item list's own date (None if it had none)."""
    conn.execute(
        "INSERT INTO item_catalog_info (id, as_of, recorded_at) VALUES (1, ?, datetime('now')) "
        "ON CONFLICT(id) DO UPDATE SET as_of = excluded.as_of, recorded_at = excluded.recorded_at",
        (as_of.isoformat() if as_of else None,),
    )


def list_item_catalog_names(conn: sqlite3.Connection) -> set[str]:
    """Every distinct product_name and long_name in the catalog, for matching
    against currently-stocked SKU names. Just strings — cheap enough not to
    round-trip the whole table for this check.
    """
    rows = conn.execute(
        "SELECT product_name FROM item_catalog UNION SELECT long_name FROM item_catalog"
    ).fetchall()
    return {r[0] for r in rows if r[0]}
