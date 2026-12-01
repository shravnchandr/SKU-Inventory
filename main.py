"""CLI for the inventory app.

Everyday workflow:
    uv run main.py refresh --open      # scan uploads/, import anything new, rebuild the dashboard

Drop each month's stock statement export into uploads/ (default folder) and
run `refresh` — it only imports files it hasn't seen before, so it's safe to
run any time. `import` remains for loading a specific file from elsewhere.

    uv run main.py import stocknsales.xls   # load one specific file into the database
    uv run main.py dashboard                # rebuild the HTML dashboard without touching uploads/
    uv run main.py list                     # see what's been imported

Every import is one period (ideally one calendar month, going forward). The
dashboard always reflects the full history in the database: current stock
from the latest import, sales trends across all imports.
"""

from __future__ import annotations

import argparse
import sqlite3
import webbrowser
from pathlib import Path

from src.gowri_proj import db, identity
from src.gowri_proj.analysis import (
    STATUS_ORDER,
    THRESHOLD_DAYS_MAX,
    THRESHOLD_DAYS_MIN,
    Settings,
    find_data_quality_issues,
    find_import_gaps,
    summarize_history,
)
from src.gowri_proj.dashboard import write_dashboard
from src.gowri_proj.excel_export import export_excel
from src.gowri_proj.parser import parse_stock_statement
from src.gowri_proj.sync import DEFAULT_UPLOADS_DIR, SyncResult, sync_folder


def cmd_import(args: argparse.Namespace) -> None:
    print(f"Reading {args.xls_path} ...")
    try:
        df, meta = parse_stock_statement(args.xls_path)
    except ValueError as e:
        # The parser's errors are already plain-English ("couldn't open this
        # file", "only has 9 columns", ...) — print that, not a traceback.
        print(f"Not imported: {e}")
        return
    with db.connect(args.db) as conn:
        try:
            result = db.import_report(
                conn, df, meta, Path(args.xls_path).name, replace=args.replace
            )
        except ValueError as e:
            # A business-rule rejection (e.g. an exact-duplicate period
            # without --replace, or a genuinely unparseable file), not a
            # bug: report it and exit cleanly rather than letting it
            # propagate as an unhandled traceback. Overlapping periods no
            # longer raise here — see find_overlapping_reports — so this is
            # narrower than it used to be.
            print(f"Not imported: {e}")
            return
    verb = "Replaced" if result.replaced else "Imported"
    if result.superseded_report_ids:
        print(
            f"(also replaced {len(result.superseded_report_ids)} earlier report(s) it overlapped)"
        )
    print(
        f"{verb} report for {result.period_start} to {result.period_end}: "
        f"{result.sku_count:,} SKUs (report id {result.report_id})"
    )
    print("Run `uv run main.py dashboard` to rebuild the dashboard with this data.")


def cmd_list(args: argparse.Namespace) -> None:
    with db.connect(args.db) as conn:
        reports = db.list_reports(conn)
    if reports.empty:
        print("No reports imported yet. Run `uv run main.py refresh` first.")
        return
    for _, r in reports.iterrows():
        print(
            f"[{r['id']:>3}] {r['period_start'].date()} to {r['period_end'].date()} "
            f"({r['period_days']}d)  {r['sku_count']:>6,} SKUs  "
            f"from {r['source_filename']}  imported {r['imported_at']}"
        )

    gaps = find_import_gaps(reports)
    if gaps["missing_months"] or gaps["coverage_gaps"]:
        print()
        if gaps["missing_months"]:
            print(f"⚠ No report at all covers: {', '.join(gaps['missing_months'])}")
        for g in gaps["coverage_gaps"]:
            print(f"⚠ {g['days']}-day gap between reports: {g['gap_start']} to {g['gap_end']}")


def cmd_remove(args: argparse.Namespace) -> None:
    with db.connect(args.db) as conn:
        report = db.get_report(conn, args.report_id)
        if report is None:
            print(
                f"No report with id {args.report_id}. Run `uv run main.py list` to see valid ids."
            )
            return
        print(
            f"Removing report [{report['id']}] {report['period_start']} to {report['period_end']} "
            f"({report['sku_count']:,} SKUs, from {report['source_filename']})"
        )
        db.delete_report(conn, args.report_id)
    print(
        "Removed. If the source file is still in the uploads folder, the next "
        "`refresh` will treat it as new — fix it first or delete/move it if you "
        "don't want it re-imported. Run `dashboard` (or `refresh`) to rebuild with the change."
    )


def _report_sync(result: SyncResult) -> None:
    for filename, start, end, sku_count in result.imported:
        print(f"  + imported {filename}: {start} to {end} ({sku_count:,} SKUs)")
    for filename, start, end in result.duplicate_period:
        print(
            f"  ! skipped {filename}: period {start} to {end} is already imported "
            f"under a different filename"
        )
    for filename, old_period, new_period in result.filename_reused:
        print(
            f"  ! skipped {filename}: it previously represented {old_period}; this version is for "
            f"{new_period}. That old report is still in the database — remove it (see `list`/`remove`) "
            f"first if this new file is correct, then refresh again."
        )
    for filename, period, newer in result.superseded:
        print(
            f"  ~ skipped {filename} ({period}): overlaps {newer}, a more recently saved file, "
            f"which is used instead"
        )
    imported_lists = {f for f, _ in result.item_lists_imported}
    for filename, as_of in result.item_lists_imported:
        print(f"  + imported {filename} as the current item list (dated {as_of})")
    for filename in result.item_lists:
        if filename not in imported_lists:
            print(
                f"  · {filename}: an item list, not a stock statement (not newer than the current one)"
            )
    for filename, error in result.errors:
        print(f"  ✗ skipped {filename}: {error}")
    if result.unchanged:
        print(f"  = {len(result.unchanged)} file(s) unchanged since last refresh")
    if not (
        result.imported
        or result.duplicate_period
        or result.filename_reused
        or result.superseded
        or result.item_lists
        or result.errors
        or result.unchanged
    ):
        print("  (no files found)")


def cmd_refresh(args: argparse.Namespace) -> None:
    print(f"Scanning {args.folder}/ ...")
    with db.connect(args.db) as conn:
        result = sync_folder(conn, args.folder)
        _report_sync(result)
        if not db.has_data(conn):
            print(
                f"\nNo data in the database yet — add .xls/.xlsx exports to {args.folder}/ and refresh again."
            )
            return
    print()
    _build_dashboard(args)


def cmd_dashboard(args: argparse.Namespace) -> None:
    _build_dashboard(args)


def _bounded_days(value: str) -> int:
    """argparse type= for the threshold flags — shares THRESHOLD_DAYS_MIN/MAX
    with the web Settings page's validation (webapp.py's /api/settings), so
    a stray ``--trailing-days 0`` fails fast with a clear error instead of
    silently zeroing out daily_sales and misclassifying every SKU as
    dead/overstock.
    """
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number")
    if not (THRESHOLD_DAYS_MIN <= n <= THRESHOLD_DAYS_MAX):
        raise argparse.ArgumentTypeError(
            f"must be between {THRESHOLD_DAYS_MIN} and {THRESHOLD_DAYS_MAX} days (got {n})"
        )
    return n


def _resolve_thresholds(conn: sqlite3.Connection, args: argparse.Namespace) -> Settings:
    """Persisted Settings values, with any explicitly-passed CLI flag as a
    one-off override for this run only (not written back to the DB) — so the
    CLI and the web app's Settings page share one source of truth by default.
    """
    settings = db.get_settings(conn)
    overrides = {
        "low_stock_days": args.low_stock_days,
        "overstock_days": args.overstock_days,
        "trailing_days_target": args.trailing_days,
        "dead_stock_days": args.dead_stock_days,
    }
    for key, value in overrides.items():
        if value is not None:
            settings[key] = value
    if settings["low_stock_days"] >= settings["overstock_days"]:
        raise SystemExit(
            f"Low stock ({settings['low_stock_days']} days) must be fewer days of cover than "
            f"overstock ({settings['overstock_days']} days) — adjust --low-stock-days/--overstock-days."
        )
    return settings


def _build_dashboard(args: argparse.Namespace) -> None:
    with db.connect(args.db) as conn:
        if not db.has_data(conn):
            print("No reports imported yet. Run `uv run main.py refresh` first.")
            return
        # Same name unification as the web app (identity.py), so a renamed
        # item's history counts as one item here too.
        raw_entries = db.load_all_entries(conn)
        codes, decisions = db.load_identity_inputs(conn)
        all_entries = identity.apply(raw_entries, identity.resolve(raw_entries, codes, decisions))
        thresholds = _resolve_thresholds(conn, args)

    summary = summarize_history(
        all_entries,
        trailing_days_target=thresholds["trailing_days_target"],
        dead_stock_days=thresholds["dead_stock_days"],
        low_stock_days=thresholds["low_stock_days"],
        overstock_days=thresholds["overstock_days"],
        value_tier_a_pct=thresholds["value_tier_a_pct"],
        value_tier_b_pct=thresholds["value_tier_b_pct"],
    )
    meta = summary.meta

    print(f"{meta.company or 'Inventory'} ({meta.location or '-'})")
    print(
        f"History: {meta.earliest_period_start} to {meta.latest_period_end} "
        f"across {meta.report_count} imported report(s)"
    )
    print(f"Sales pace based on the trailing {meta.trailing_days} days")
    print(f"SKUs: {summary.total_skus:,}  Brands: {summary.total_brands:,}")
    print(f"Inventory value on hand: Rs {summary.total_value:,.0f}")
    print(f"Units on hand: {summary.total_units:,.0f}\n")

    print("Stock health:")
    for status in STATUS_ORDER:
        count = summary.status_counts.get(status, 0)
        value = summary.status_values.get(status, 0.0)
        print(f"  {status:14s} {count:6,d} SKUs   Rs {value:>14,.0f}")

    issues = find_data_quality_issues(all_entries)
    if issues:
        print(
            f"\n⚠ {len(issues)} data quality issue(s) found in the source files (impossible values, "
            f"e.g. positive stock with negative value) — see the dashboard's Data Quality card, or:"
        )
        for i in issues[:5]:
            print(f"  [{i['period_label']}] {i['brand']} / {i['sku']}: {i['issue']}")
        if len(issues) > 5:
            print(f"  ...and {len(issues) - 5} more")

    out_path = write_dashboard(summary, args.out, issues, thresholds)
    print(f"\nDashboard written to {out_path.resolve()}")

    if args.excel:
        excel_path = export_excel(summary, args.excel)
        print(f"Excel workbook written to {excel_path.resolve()}")

    if args.open:
        # as_uri(), not "file://" + path: it percent-encodes spaces (this
        # project lives under "Gowri Projects") and writes Windows drive
        # paths as file:///C:/..., which a hand-built string got wrong.
        webbrowser.open(out_path.resolve().as_uri())


def _add_dashboard_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "-o", "--out", default="output/inventory_dashboard.html", help="Output HTML path"
    )
    p.add_argument("--open", action="store_true", help="Open the dashboard in a browser when done")
    p.add_argument(
        "--excel",
        nargs="?",
        const="output/inventory_lists.xlsx",
        default=None,
        metavar="PATH",
        help="Also export each action list to a multi-sheet Excel workbook "
        "(default: output/inventory_lists.xlsx)",
    )
    p.add_argument(
        "--trailing-days",
        type=_bounded_days,
        default=None,
        help="Minimum days of recent history to base the sales pace on "
        "(default: whatever's saved in Settings, or 90 if nothing's been saved)",
    )
    p.add_argument(
        "--dead-stock-days",
        type=_bounded_days,
        default=None,
        help="A SKU is dead stock once this many days have passed with no sales since its "
        "last purchase (default: whatever's saved in Settings, or 90 if nothing's been saved)",
    )
    p.add_argument(
        "--low-stock-days",
        type=_bounded_days,
        default=None,
        help="A SKU is low stock once its days-of-cover drops below this "
        "(default: whatever's saved in Settings, or 15 if nothing's been saved)",
    )
    p.add_argument(
        "--overstock-days",
        type=_bounded_days,
        default=None,
        help="A SKU is overstocked once its days-of-cover exceeds this "
        "(default: whatever's saved in Settings, or 90 if nothing's been saved)",
    )


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Track pharmacy inventory across monthly stock statement exports."
    )
    ap.add_argument("--db", default=db.DEFAULT_DB_PATH, help="SQLite database path")
    sub = ap.add_subparsers(dest="command", required=True)

    p_refresh = sub.add_parser(
        "refresh",
        help="Scan the uploads folder for new/changed files, import them, and rebuild the dashboard",
    )
    p_refresh.add_argument(
        "--folder",
        default=DEFAULT_UPLOADS_DIR,
        help=f"Folder to scan (default: {DEFAULT_UPLOADS_DIR})",
    )
    _add_dashboard_args(p_refresh)
    p_refresh.set_defaults(func=cmd_refresh)

    p_import = sub.add_parser(
        "import", help="Load one specific stock statement .xls into the database"
    )
    p_import.add_argument(
        "xls_path", help="Path to the .xls export for one period (ideally one month)"
    )
    p_import.add_argument(
        "--replace", action="store_true", help="Overwrite an existing import for the same period"
    )
    p_import.set_defaults(func=cmd_import)

    p_list = sub.add_parser("list", help="List every report imported so far")
    p_list.set_defaults(func=cmd_list)

    p_remove = sub.add_parser(
        "remove",
        help="Delete an imported report (wrong file, duplicate month, etc.) — see `list` for ids",
    )
    p_remove.add_argument("report_id", type=int, help="Report id from `uv run main.py list`")
    p_remove.set_defaults(func=cmd_remove)

    p_dash = sub.add_parser("dashboard", help="Rebuild the HTML dashboard from all imported data")
    _add_dashboard_args(p_dash)
    p_dash.set_defaults(func=cmd_dashboard)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
