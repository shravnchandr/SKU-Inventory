"""Inventory metrics computed across every imported stock statement.

Each import ("report") covers one period — ideally one calendar month, going
forward, though the very first import may span several months at once. This
module combines all imported reports into:

- a **current snapshot**: closing stock and value from the most recently
  imported report (i.e. what's on the shelf right now) — the only figures
  that are ever a single month's, since "right now" has no other meaning
- a **trailing window**: opening stock, purchases, and sales, all summed/
  anchored across the most recent reports together, covering at least
  TRAILING_DAYS_TARGET days (falling back to all imported history if there
  isn't that much yet). Demand here (paid sales *and* sales_free — scheme/
  free-goods units leave the shelf the same way — combined; see
  daily_demand) is what "days of cover" is measured against, so it gets
  more precise as more months are imported. Paid sales alone stays
  available separately for revenue reporting (top sellers, trend charts).
  Opening and purchases share the same window deliberately — showing them
  from a single month next to several months of sales would make the
  numbers look inconsistent even though each is individually correct
- a **trend series**: one data point per imported report, for charting how
  stock value and sales have moved over time

Every SKU is bucketed into one status based on its current stock and its
sales activity:

- ``out_of_stock``  closing stock is zero (or negative)
- ``dead_stock``    stock on hand, and nothing bought or sold for at least
                     DEAD_STOCK_DAYS (searched within a bounded lookback
                     window, not the complete imported history — see
                     AGING_LOOKBACK_FLOOR_DAYS/_compute_dead_stock — so this
                     stays fast as more months pile up over the years)
- ``low_stock``     selling, but less than LOW_STOCK_DAYS of cover left
- ``overstock``     selling, but more than OVERSTOCK_DAYS of cover on hand
- ``healthy``       everything else
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import TypedDict

import numpy as np
import pandas as pd

from .identity import catalog_name_keys


class ThresholdValues(TypedDict):
    """The six user-configurable status thresholds, with no persistence
    metadata attached — what ``dashboard.py`` actually reads (blurbs/
    payload) and what a bare-defaults fallback (no settings ever saved)
    looks like. ``Settings`` below extends this with the DB row's
    versioning fields.
    """

    low_stock_days: int
    overstock_days: int
    trailing_days_target: int
    dead_stock_days: int
    value_tier_a_pct: int
    value_tier_b_pct: int


class Settings(ThresholdValues):
    """Shape of the persisted status-threshold settings — one row in
    ``db``'s ``settings`` table, read/written by ``db.get_settings``/
    ``db.upsert_settings`` and consumed by ``dashboard.py`` (blurbs/render)
    and ``main.py`` (CLI threshold resolution). Defined here rather than in
    ``db`` since every one of those modules already depends on ``analysis``
    for the threshold constants below, and ``db``/``dashboard`` are sibling
    modules that shouldn't depend on each other (see Agent 5's module graph).
    """

    version: int
    updated_at: str | None


class CoverageGap(TypedDict):
    """One gap between two imports' periods — see find_import_gaps."""

    gap_start: str
    gap_end: str
    days: int


class ImportGaps(TypedDict):
    """Return shape of find_import_gaps: two views of import coverage."""

    missing_months: list[str]
    coverage_gaps: list[CoverageGap]


class DeadStockAgingBucket(TypedDict):
    """One row of _dead_stock_aging's bucketed dead-stock breakdown."""

    bucket: str
    count: int
    value: float
    min_days: int  # days since activity, inclusive
    max_days: int | None  # exclusive; None for the open-ended last bucket


class ValueSegmentSummary(TypedDict):
    """One row of _value_segment_summary's per-(tier, movement) rollup."""

    tier: str
    movement: str
    count: int
    value: float


LOW_STOCK_DAYS = 15
OVERSTOCK_DAYS = 90
TRAILING_DAYS_TARGET = 90  # how much recent history to average sales pace over
DEAD_STOCK_DAYS = 90  # "hasn't sold or been restocked in 3+ months" — see _compute_dead_stock

# Valid range for the four threshold settings above — enforced identically
# by the web Settings page (webapp.py) and the CLI flags (main.py), so both
# reject e.g. a 0-day trailing window (which would divide by zero) the same way.
THRESHOLD_DAYS_MIN = 1
THRESHOLD_DAYS_MAX = 3650

# Floor for how far back _compute_dead_stock searches for a SKU's last
# purchase/sale — covers the aging buckets' largest finite boundary (730
# days / 2 years, see DEAD_STOCK_AGING_BUCKETS below) with margin, so a SKU
# whose true last activity is (say) 5 years ago is still correctly bucketed
# as "730+", without the search actually needing to scan 5 years of rows to
# find that out. Without this floor, dead-stock detection would re-scan
# every row of every ever-imported report on every dashboard rebuild — the
# single biggest cost in this whole module once a few years of monthly
# history pile up (empirically ~75% of total compute time at 10+ years).
AGING_LOOKBACK_FLOOR_DAYS = 750

# Value-tier cutoffs for ABC segmentation (see _compute_value_tiers): SKUs
# sorted by value descending, tier A is the top VALUE_TIER_A_PCT% of
# cumulative value, tier B the next slice up to VALUE_TIER_B_PCT%, tier C
# the long tail beyond that.
#
# "value" here is stock_entries.value, straight from the source stock
# statement — this app never recomputes it. What that column actually
# prices stock at (purchase/cost rate vs. MRP vs. something else) is up to
# the POS export, not something this app controls or verifies row-by-row.
# Checked once against this app's real data: per-unit value (value /
# closing_stock) tracks the item catalog's By.Rate far more closely than
# its MRP (median ratio to By.Rate ~0.85 vs ~0.60 to MRP, of 13.6k matched
# SKUs) — consistent with a cost/purchase-value basis, i.e. "capital tied
# up" is a reasonable reading of these ABC tiers for this export. That's an
# empirical read of one pharmacy's data, not a guarantee for every POS
# export this app might ever see — if a different install's "Value" column
# turns out to be MRP- or selling-price-based instead, these tiers would
# describe revenue potential, not capital tied up, and should be relabeled
# accordingly rather than assumed.
VALUE_TIER_A_PCT = 70
VALUE_TIER_B_PCT = 90

# Valid range for the two percent-based settings above.
THRESHOLD_PCT_MIN = 1
THRESHOLD_PCT_MAX = 99

# Movement axis for ABC segmentation, derived from the existing status
# rather than a new metric — dead_stock is already "hasn't moved," overstock
# is already "moving, but slowly." out_of_stock/returned SKUs are left out
# entirely (no stock on hand, so no movement to characterize).
MOVEMENT_BY_STATUS = {
    "dead_stock": "non_moving",
    "overstock": "slow",
    "low_stock": "fast",
    "healthy": "fast",
}

# Fixed order (not derived from data) so segment tiles/JSON always render in
# the same sequence — same reasoning as DEAD_STOCK_AGING_BUCKETS below.
VALUE_TIERS = ("A", "B", "C")
MOVEMENTS = ("fast", "slow", "non_moving")
SEGMENT_ORDER = [(tier, movement) for tier in VALUE_TIERS for movement in MOVEMENTS]


def _compute_value_tiers(current: pd.DataFrame, a_pct: float, b_pct: float) -> pd.Series:
    """ABC value tier per SKU, keyed by sku: cumulative share of total value,
    SKUs sorted highest-value first. A SKU lands in whichever tier its
    *own* running cumulative percentage first reaches — the SKU that pushes
    the cumulative total past a_pct still counts as the one where the
    cutoff was crossed, the standard ABC convention.

    Scoped to SKUs actually on the shelf (closing_stock > 0) — an
    out-of-stock SKU has nothing to tie up capital in right now, so it has
    no meaningful "value tier" to review.
    """
    stocked = current[current["closing_stock"] > 0][["sku", "value"]]
    if stocked.empty or stocked["value"].sum() <= 0:
        # Nothing to rank, or every SKU is worth exactly zero — no
        # meaningful A/B split, so treat everything as the long tail.
        return pd.Series("C", index=stocked["sku"], name="tier")

    ordered = stocked.sort_values(["value", "sku"], ascending=[False, True])
    # Cumulative % *before* this SKU (i.e. excluding its own value): a SKU
    # is judged by whether the running total had already reached the cutoff
    # by the time we got to it, not by whether adding it pushes over — that
    # would (wrongly) drop the single highest-value SKU into tier C whenever
    # it alone makes up more than a_pct of total value, since there'd be
    # nothing smaller to "stay under" the cutoff with.
    cumulative_before_pct = (
        ordered["value"].cumsum().shift(fill_value=0) / ordered["value"].sum() * 100
    )
    tier = np.select(
        [cumulative_before_pct < a_pct, cumulative_before_pct < b_pct],
        ["A", "B"],
        default="C",
    )
    return pd.Series(tier, index=ordered["sku"], name="tier")


def _compute_value_segments(
    merged: pd.DataFrame, a_pct: float, b_pct: float, overstock_days: float = OVERSTOCK_DAYS
) -> pd.DataFrame:
    """Per-SKU ABC-tier x movement segment, for every currently-stocked,
    moving-or-not-moving SKU (out_of_stock/returned excluded — see
    MOVEMENT_BY_STATUS).
    """
    tiers = _compute_value_tiers(merged, a_pct, b_pct)
    if tiers.empty:
        return pd.DataFrame(
            columns=[
                "brand",
                "sku",
                "value",
                "days_of_cover",
                "status",
                "tier",
                "movement",
                "segment",
            ]
        )
    cols = ["brand", "sku", "value", "days_of_cover", "status"]
    if "is_too_new" in merged.columns:
        cols.append("is_too_new")
    segments = merged[merged["sku"].isin(tiers.index)][cols].copy()
    segments["tier"] = segments["sku"].map(tiers)
    segments["movement"] = segments["status"].map(MOVEMENT_BY_STATUS)
    # Movement here describes *pace*. A product too new to be called
    # overstock (see is_too_new in summarize_history) is "healthy" in the
    # action lists, but with more than overstock_days of cover it isn't
    # selling fast — keep it "slow" here rather than letting the age rule
    # turn an unsold new product into a "fast" mover.
    if "is_too_new" in segments.columns:
        slow_but_new = segments["is_too_new"] & (segments["days_of_cover"] > overstock_days)
        segments.loc[slow_but_new & (segments["status"] == "healthy"), "movement"] = "slow"
        segments = segments.drop(columns="is_too_new")
    segments = segments.dropna(subset=["movement"])
    if segments.empty:
        # Every stocked SKU was out_of_stock/returned (excluded above) or had
        # some other status MOVEMENT_BY_STATUS doesn't cover — nothing left
        # to concatenate a "tier-movement" string out of.
        return pd.DataFrame(
            columns=[
                "brand",
                "sku",
                "value",
                "days_of_cover",
                "status",
                "tier",
                "movement",
                "segment",
            ]
        )
    segments["segment"] = segments["tier"] + "-" + segments["movement"]
    return segments.sort_values("value", ascending=False).reset_index(drop=True)


def _value_segment_summary(segments: pd.DataFrame) -> list[ValueSegmentSummary]:
    """Count/value per (tier, movement), in SEGMENT_ORDER — every segment
    appears even with zero SKUs in it, same convention as
    DEAD_STOCK_AGING_BUCKETS/_dead_stock_aging (a list, not a dict: Flask's
    tojson filter would otherwise alphabetize/reorder dict keys).
    """
    grouped = segments.groupby(["tier", "movement"])["value"].agg(["count", "sum"])
    result = []
    for tier, movement in SEGMENT_ORDER:
        if (tier, movement) in grouped.index:
            count, value = grouped.loc[(tier, movement)]
        else:
            count, value = 0, 0.0
        result.append(
            {
                "tier": tier,
                "movement": movement,
                "count": int(count),
                "value": round(float(value), 2),
            }
        )
    return result


def _period_label(period_start: date, period_end: date) -> str:
    if period_start.year == period_end.year and period_start.month == period_end.month:
        return period_start.strftime("%b %Y")
    return f"{period_start.strftime('%b %Y')}–{period_end.strftime('%b %Y')}"


# Canonical status list. dashboard.py, main.py, and excel_export.py all
# import it rather than repeating the literal. Priority order for the
# first five matches _status()'s if/elif chain below; "returned" is a
# special case — same priority as out_of_stock for *classification*
# purposes (see _status docstring), but listed last here since, unlike the
# other five, it's purely informational (aggregate count/value only, no
# per-SKU table) and displayed grouped with "healthy" rather than among
# the actionable buckets.
STATUS_ORDER = ["out_of_stock", "low_stock", "dead_stock", "overstock", "healthy", "returned"]


def format_days_of_cover(value: float) -> float | None:
    """days_of_cover is `inf` for a SKU with no sales in the trailing window
    (nothing to divide by) — not valid JSON, so every place that serializes
    it for the API/UI needs this same None-if-infinite conversion."""
    return None if value == float("inf") else round(float(value), 1)


def _status(
    closing_stock: float,
    is_dead: bool,
    days_of_cover: float,
    is_returned: bool = False,
    low_stock_days: int = LOW_STOCK_DAYS,
    overstock_days: int = OVERSTOCK_DAYS,
    is_too_new: bool = False,
) -> str:
    if closing_stock <= 0:
        # Zero stock with nothing sold, but stock actually left (a return/
        # write-off, not a sale) in the trailing window — a deliberate call
        # not to reorder, not the same signal as "sold through, might need
        # restocking." See is_returned's computation in summarize_history.
        return "returned" if is_returned else "out_of_stock"
    if is_dead:
        return "dead_stock"
    if days_of_cover < low_stock_days:
        return "low_stock"
    # A product newer than overstock_days hasn't had the time to be "too
    # much stock for its pace" — see is_too_new in summarize_history.
    if days_of_cover > overstock_days and not is_too_new:
        return "overstock"
    return "healthy"


def _compute_dead_stock(
    all_entries: pd.DataFrame,
    current_skus: pd.DataFrame,
    latest_period_end: pd.Timestamp,
    earliest_period_start: pd.Timestamp,
    dead_stock_days: int,
) -> pd.DataFrame:
    """For every SKU in ``current_skus``: is it dead stock?

    Anchored to whichever is more recent — the last time it was *purchased*
    or the last time it *sold* — not a fixed trailing window shared by every
    SKU, and not "purchase" alone (a single sale right after a purchase two
    years ago shouldn't grant permanent immunity from ever being flagged
    dead again; the clock has to reset on whatever happened most recently).

    Keyed on ``sku`` alone, not ``(brand, sku)`` — the source export's brand
    label for a SKU can (and, checked against real data, does) change over
    time, e.g. a distributor renaming a division. Keying on the pair would
    silently split one physical product's purchase/sale history in two at
    the rename boundary, making a SKU that's actually moving fine look dead
    just because its *old* label's activity isn't visible under the *new*
    one. Confirmed safe on real data: no SKU has ever appeared under two
    different brand labels within the *same* report period — every
    multi-brand SKU is a rename over time, never a genuine simultaneous
    collision between two unrelated products sharing a SKU string.

    Two things keep this bounded by *current catalog size*, not by however
    many months have ever been imported (see AGING_LOOKBACK_FLOOR_DAYS):
    it only computes for SKUs that exist *now* (not every SKU that ever
    appeared in any historical report), and it only searches a rolling
    lookback window for the last purchase/sale rather than all of history —
    once nothing's happened to a SKU in that whole window, we know it's
    "dead" and roughly how dead (which aging bucket), without needing to
    know the *exact* day it was last touched.
    """
    lookback_days = max(dead_stock_days, AGING_LOOKBACK_FLOOR_DAYS)
    lookback_cutoff = latest_period_end - pd.Timedelta(days=lookback_days)
    recent = all_entries[all_entries["period_end"] >= lookback_cutoff]

    # "Restocked" means stock actually arrived: a paid purchase, free/scheme
    # units, or a transfer in (other_receipt) larger than what went back out
    # as a return/adjustment (other_issue) in the same period. The net test
    # matters: in real data most other_receipt on dead stock was a swap —
    # e.g. 5 units in and the same 5 out (an expiry exchange) — which leaves
    # the same old stock sitting there and mustn't reset the dead-stock clock.
    arrived = (
        (recent["purchase"] > 0)
        | (recent["purchase_free"] > 0)
        | (recent["other_receipt"] - recent["other_issue"] > 0)
    )
    last_purchase_end = recent[arrived].groupby("sku")["period_end"].max()
    # sales_free counts as activity here too — a SKU only moving via scheme/
    # free units is still leaving the shelf, not sitting dead (see
    # daily_demand's docstring below for the fuller reasoning; same
    # principle, applied to "has this SKU moved at all" instead of "how
    # fast").
    last_sale_end = (
        recent[(recent["sales"] > 0) | (recent["sales_free"] > 0)]
        .groupby("sku")["period_end"]
        .max()
    )

    result = current_skus[["sku"]].drop_duplicates().set_index("sku")
    result["last_purchase_end"] = last_purchase_end
    result["last_sale_end"] = last_sale_end
    result["last_activity_end"] = result[["last_purchase_end", "last_sale_end"]].max(axis=1)
    # Nothing found within the lookback window — it's dead. Fall back to
    # lookback_cutoff as the last-known-activity date, unless that date is
    # earlier than our earliest imported report (e.g. a fresh install with
    # 16 months of history and a 750-day lookback floor) — in that case use
    # earliest_period_start instead, or we'd fabricate an age the data can't
    # support (bucketing a SKU as "2+ years dead" when it's only been
    # tracked for 16 months).
    fallback = max(lookback_cutoff, earliest_period_start)
    result["last_activity_end"] = result["last_activity_end"].fillna(fallback)

    result["days_since_activity"] = (latest_period_end - result["last_activity_end"]).dt.days
    result["is_dead"] = result["days_since_activity"] >= dead_stock_days
    return result[["is_dead", "days_since_activity"]].reset_index()


DEAD_STOCK_AGING_BUCKETS = [
    ("90-179", 90, 180),
    ("180-364", 180, 365),
    ("365-729", 365, 730),
    ("730+", 730, None),  # 2 years+
]


def _aging_buckets(dead_stock_days: int) -> list[tuple[str, int, int | None]]:
    """DEAD_STOCK_AGING_BUCKETS with the first one starting at the dead-stock
    threshold itself, so the tiles always add up to the dead-stock total.

    The fixed buckets start at 90 days, but Settings allows any threshold:
    at 60, SKUs dead 60-89 days were counted as dead stock yet fell into no
    tile; at 120, the "90-179" tile really held 120-179. Bounds past the
    threshold are kept, so the default (90) gives exactly the fixed buckets.
    """
    edges = [low for _, low, _ in DEAD_STOCK_AGING_BUCKETS]
    lows = [dead_stock_days] + [e for e in edges if e > dead_stock_days]
    standard = {(low, high): label for label, low, high in DEAD_STOCK_AGING_BUCKETS}
    buckets = []
    for low, high in zip(lows, lows[1:] + [None]):
        label = standard.get((low, high)) or (f"{low}+" if high is None else f"{low}-{high - 1}")
        buckets.append((label, low, high))
    return buckets


def _dead_stock_aging(
    dead_stock: pd.DataFrame, dead_stock_days: int = DEAD_STOCK_DAYS
) -> list[DeadStockAgingBucket]:
    """Bucket the dead-stock list by how long it's actually been dead.

    Returns a list (not a dict) in youngest-to-oldest bucket order — a dict
    would look right in Python, but round-tripping through JSON for the
    webapp is free to reorder its keys (Flask's ``tojson`` filter
    alphabetizes them by default), which is exactly what scrambled the tile
    order in the UI. A list's order can't be reshuffled by serialization.
    """
    aging = []
    for label, low, high in _aging_buckets(dead_stock_days):
        if high is None:
            bucket = dead_stock[dead_stock["days_since_activity"] >= low]
        else:
            bucket = dead_stock[
                (dead_stock["days_since_activity"] >= low)
                & (dead_stock["days_since_activity"] < high)
            ]
        aging.append(
            {
                "bucket": label,
                "count": len(bucket),
                "value": round(float(bucket["value"].sum()), 2),
                # The range itself, so the dashboard can filter the dead-stock
                # table to a tile without parsing its label.
                "min_days": low,
                "max_days": high,
            }
        )
    return aging


def _select_trailing_reports(reports: pd.DataFrame, trailing_days_target: int) -> pd.DataFrame:
    """Most recent reports whose combined period_days reaches the target (or all of them)."""
    # Tiebroken on period_start too, matching summarize_history's own
    # "latest report" ordering — without it, two reports sharing a
    # period_end (e.g. a wide baseline import and a monthly report both
    # ending the same date) could sort inconsistently between here and
    # there, and the actual latest report could be left out of the
    # trailing window entirely.
    ordered = reports.sort_values(["period_end", "period_start"], ascending=False)
    running = 0
    ids = []
    for _, r in ordered.iterrows():
        if running >= trailing_days_target:
            break
        ids.append(r["report_id"])
        running += int(r["period_days"])
    return reports[reports["report_id"].isin(ids)]


@dataclass
class HistoryMeta:
    company: str | None
    location: str | None
    earliest_period_start: date
    latest_period_end: date
    report_count: int
    trailing_days: int  # actual days of history the sales rate is based on
    # Day-level gaps *within* the specific reports the sales-pace figure is
    # actually computed from (a subset of find_import_gaps's full-history
    # check) — [] if none. A gap here means the trailing window silently
    # covers less real time than trailing_days claims, which understates the
    # true daily rate (dividing real sales by a day count that includes
    # untracked days) — worth flagging prominently, not just on the Reports
    # page's Import Health, since it directly taints the number on screen.
    trailing_window_gaps: list[CoverageGap]


@dataclass
class TrendSeries:
    labels: list[str]
    period_ends: list[str]
    inventory_value: list[float]
    units_sold: list[float]
    top_brands: list[str]
    brand_units_sold: dict[str, list[float]]  # brand -> per-period units sold
    # On-hand totals as of each report's end — the same figures as the
    # Dashboard's KPI tiles, per report, so a tile can say how it changed.
    units_on_hand: list[float] = field(default_factory=list)
    sku_counts: list[int] = field(default_factory=list)
    brand_counts: list[int] = field(default_factory=list)


@dataclass
class InventorySummary:
    meta: HistoryMeta
    total_skus: int
    total_brands: int
    total_value: float
    total_units: float
    status_counts: dict[str, int]
    status_values: dict[str, float]
    top_brands_by_value: pd.DataFrame
    top_skus_by_value: pd.DataFrame
    top_skus_by_sales: pd.DataFrame
    out_of_stock: pd.DataFrame
    low_stock: pd.DataFrame
    dead_stock: pd.DataFrame
    overstock: pd.DataFrame
    dead_stock_aging: list[DeadStockAgingBucket]
    value_segments: list[ValueSegmentSummary]
    value_segment_skus: pd.DataFrame
    trend: TrendSeries
    enriched: pd.DataFrame = field(repr=False)


@dataclass
class _Snapshot:
    """Every current SKU classified as of the latest report in some set of
    entries — the part summarize_history and status_history share."""

    reports: pd.DataFrame
    latest: pd.Series
    merged: pd.DataFrame
    trailing_days: int
    trailing_window_gaps: list


def _classify_snapshot(
    all_entries: pd.DataFrame,
    trailing_days_target: int,
    dead_stock_days: int,
    low_stock_days: int,
    overstock_days: int,
) -> _Snapshot:
    """The status of every SKU in the latest report: summarize_history's
    classification, on its own. summarize_history builds the leaderboards,
    tables, value segments and trend on top of it; status_history only
    needs this for each past month — it used to run all of
    summarize_history per month and discard most of it.
    """
    reports = (
        all_entries[
            ["report_id", "period_start", "period_end", "period_days", "company", "location"]
        ]
        .drop_duplicates("report_id")
        # Tiebroken on period_start too — period_end alone isn't unique
        # (only the pair is), so without this "latest" would be
        # non-deterministic whenever two reports share an end date.
        .sort_values(["period_end", "period_start"])
        .reset_index(drop=True)
    )
    latest = reports.iloc[-1]
    latest_report_id = latest["report_id"]

    # --- trailing window: opening/purchased/sold, all from the same span ---
    # Grouped by sku alone, not (brand, sku) — see _compute_dead_stock's
    # docstring for why. Opening/Purchased share Sold's window rather than
    # just the latest month (see the module docstring) so the three numbers
    # actually balance to the current closing stock.
    trailing_reports = _select_trailing_reports(reports, trailing_days_target)
    trailing_days = int(trailing_reports["period_days"].sum())
    trailing_entries = all_entries[all_entries["report_id"].isin(trailing_reports["report_id"])]
    trailing_window_gaps = find_import_gaps(trailing_reports)["coverage_gaps"]

    # --- current snapshot: what's on the shelf right now ---
    # Sliced from trailing_entries, not all_entries — _select_trailing_reports
    # always includes the latest report (it starts accumulating from there),
    # so the latest report's rows are already a subset of trailing_entries.
    # Scanning that instead of the full imported history keeps this bounded
    # by the trailing window rather than growing with years of history.
    # Only closing_stock/value here — opening_stock/purchase come from the
    # trailing aggregate below instead.
    current = trailing_entries[trailing_entries["report_id"] == latest_report_id][
        ["brand", "sku", "closing_stock", "value"]
    ].copy()

    trailing_agg = (
        trailing_entries.assign(
            # "Purchased" means "stock that arrived," not just the paid-purchase
            # column — purchase_free (scheme/bonus units) and other_receipt
            # (e.g. inter-branch transfers, corrections) are real incoming
            # stock too. Leaving them out understated how much actually came
            # in, which could make a large other_receipt-fed SKU look like it
            # returned more than it ever had (opening + purchase alone) —
            # it didn't; the stock arrived through a channel this column
            # wasn't counting. other_issue stays separate (a return/write-off
            # isn't demand, see is_returned below); sales_free is aggregated
            # on its own too, but *is* folded into daily_demand further down
            # — see that comment for why.
            total_purchase=trailing_entries["purchase"]
            + trailing_entries["purchase_free"]
            + trailing_entries["other_receipt"]
        )
        # period_start breaks a period_end tie, the same "latest report"
        # order used everywhere else, so "first" is always the same row.
        .sort_values(["period_end", "period_start"])
        .groupby("sku")
        .agg(
            trailing_opening=("opening_stock", "first"),
            trailing_purchase=("total_purchase", "sum"),
            trailing_sales=("sales", "sum"),
            trailing_sales_free=("sales_free", "sum"),
            trailing_other_issue=("other_issue", "sum"),
        )
        .reset_index()
    )

    # --- dead stock: no sales since last purchase, independent of the trailing window above ---
    dead_flags = _compute_dead_stock(
        all_entries, current, latest["period_end"], reports.iloc[0]["period_start"], dead_stock_days
    )

    merged = current.merge(trailing_agg, on="sku", how="left")
    # Every SKU in `current` comes from the latest report, which is always
    # included in the trailing window by construction — so these fillna
    # calls are a defensive fallback, not something normal data should hit.
    merged["trailing_opening"] = merged["trailing_opening"].fillna(0.0)
    merged["trailing_purchase"] = merged["trailing_purchase"].fillna(0.0)
    merged["trailing_sales"] = merged["trailing_sales"].fillna(0.0)
    merged["trailing_sales_free"] = merged["trailing_sales_free"].fillna(0.0)
    merged["trailing_other_issue"] = merged["trailing_other_issue"].fillna(0.0)
    merged = merged.merge(dead_flags, on="sku", how="left")
    merged["is_dead"] = merged["is_dead"].fillna(False)
    merged["days_since_activity"] = merged["days_since_activity"].fillna(0).astype(int)

    # --- product age: too new to call overstock ---
    # "Over N days of cover" only means "capital tied up" once the product
    # has been around for N days — a product first stocked last month with
    # few or no sales yet would otherwise land in Overstock purely for being
    # new. Age counts from the *end* of the first report it appears in: the
    # youngest it could be (a report says the period, not the day stock
    # arrived), so a product is never called overstock early. Two kinds of
    # first appearance aren't "new" at all and are left out: anything in the
    # earliest imported report (already on the shelf when tracking began),
    # and anything that first appears *with* opening stock (that stock was
    # carried in, e.g. under a name it no longer has).
    first_seen = (
        all_entries[["sku", "report_id", "period_start", "period_end", "opening_stock"]]
        .sort_values(["period_end", "period_start"])
        .drop_duplicates("sku")
        .set_index("sku")
    )
    age_days = (latest["period_end"] - first_seen["period_end"]).dt.days
    too_new = (
        (first_seen["report_id"] != reports.iloc[0]["report_id"])
        & (first_seen["opening_stock"] <= 0)
        & (age_days < overstock_days)
    )
    merged["is_too_new"] = merged["sku"].map(too_new).fillna(False).astype(bool)
    # daily_demand (not daily_sales) drives days_of_cover/status below —
    # paid sales *and* sales_free (scheme/free-goods units) both leave the
    # shelf the same way, so both count as real depletion. Paid-only
    # "sales" stays separately available for revenue reporting (see the
    # rename below and top_skus_by_sales) — this only changes the rate
    # classification is based on, not what gets displayed as "Sold".
    merged["trailing_demand"] = merged["trailing_sales"] + merged["trailing_sales_free"]
    merged["daily_demand"] = merged["trailing_demand"] / trailing_days if trailing_days > 0 else 0.0
    # Zero stock, nothing sold or given away, but stock actually left via a
    # return/write-off (other_issue) somewhere in the trailing window — this
    # SKU wasn't sold through, it was deliberately sent back because it
    # wasn't moving. That's a different signal than "sold out, might need
    # restocking" (out_of_stock) even though both end up at zero on the
    # shelf — see _status()'s docstring.
    #
    # "Nothing sold" is judged since the item got its *current* name. For an
    # item never renamed that's the same thing; it matters for one joined up
    # from earlier names (identity.apply, which keeps each row's original
    # name in source_sku). The pharmacy tags a non-moving item "(NON)" and
    # then sends it back: its sales from before the tag would otherwise
    # count, turning a deliberate return into "out of stock — restock?".
    returned_demand = merged["trailing_demand"]
    if "source_sku" in trailing_entries.columns:
        latest_rows = trailing_entries[trailing_entries["report_id"] == latest_report_id]
        current_name = latest_rows.set_index("sku")["source_sku"]
        te = trailing_entries
        under_current_name = te[te["source_sku"] == te["sku"].map(current_name)]
        demand = (
            (under_current_name["sales"] + under_current_name["sales_free"])
            .groupby(under_current_name["sku"])
            .sum()
        )
        returned_demand = merged["sku"].map(demand).fillna(0.0)
    merged["is_returned"] = (returned_demand == 0) & (merged["trailing_other_issue"] > 0)
    # Vectorized rather than merged.apply(..., axis=1) — a row-wise Python
    # loop over every current SKU (15k+ today) was the remaining hot spot
    # in this module once _compute_dead_stock got bounded (see
    # AGING_LOOKBACK_FLOOR_DAYS). np.select mirrors _status()'s if/elif
    # chain exactly: conditions are checked in the same priority order,
    # first match wins — keep the two in sync if either changes.
    merged["days_of_cover"] = np.where(
        merged["daily_demand"] > 0, merged["closing_stock"] / merged["daily_demand"], float("inf")
    )
    merged["status"] = np.select(
        [
            (merged["closing_stock"] <= 0) & merged["is_returned"],
            merged["closing_stock"] <= 0,
            merged["is_dead"],
            merged["days_of_cover"] < low_stock_days,
            (merged["days_of_cover"] > overstock_days) & ~merged["is_too_new"],
        ],
        ["returned", "out_of_stock", "dead_stock", "low_stock", "overstock"],
        default="healthy",
    )
    # Aliased to the plain names downstream table/column code already
    # expects (dead-stock classification uses its own since-purchase window
    # internally, above — unaffected by this).
    merged = merged.rename(
        columns={
            "trailing_sales": "sales",
            "trailing_opening": "opening_stock",
            "trailing_purchase": "purchase",
            "trailing_other_issue": "other_issue",
        }
    )
    return _Snapshot(reports, latest, merged, trailing_days, trailing_window_gaps)


def summarize_history(
    all_entries: pd.DataFrame,
    trailing_days_target: int = TRAILING_DAYS_TARGET,
    dead_stock_days: int = DEAD_STOCK_DAYS,
    low_stock_days: int = LOW_STOCK_DAYS,
    overstock_days: int = OVERSTOCK_DAYS,
    value_tier_a_pct: float = VALUE_TIER_A_PCT,
    value_tier_b_pct: float = VALUE_TIER_B_PCT,
) -> InventorySummary:
    """Build the full inventory summary from every imported report.

    ``all_entries`` is the output of ``db.load_all_entries``: one row per
    (report, SKU), with report period columns joined in.
    """
    snap = _classify_snapshot(
        all_entries, trailing_days_target, dead_stock_days, low_stock_days, overstock_days
    )
    reports, latest, merged = snap.reports, snap.latest, snap.merged
    trailing_days, trailing_window_gaps = snap.trailing_days, snap.trailing_window_gaps

    status_counts = merged["status"].value_counts().to_dict()
    status_values = merged.groupby("status")["value"].sum().to_dict()

    top_brands_by_value = (
        merged.groupby("brand")["value"].sum().sort_values(ascending=False).head(10).reset_index()
    )
    top_skus_by_value = merged.sort_values("value", ascending=False).head(15)[
        ["brand", "sku", "closing_stock", "value"]
    ]
    top_skus_by_sales = merged.sort_values("sales", ascending=False).head(15)[
        ["brand", "sku", "sales", "value"]
    ]

    def subset(
        status: str, sort_col: str, extra_cols: list[str] | None = None, ascending: bool = False
    ) -> pd.DataFrame:
        cols = [
            "brand",
            "sku",
            "opening_stock",
            "purchase",
            "sales",
            "closing_stock",
            "value",
            "days_of_cover",
        ]
        cols = cols + (extra_cols or [])
        s = merged[merged["status"] == status][cols]
        return s.sort_values(sort_col, ascending=ascending)

    dead_stock_df = subset("dead_stock", "value", extra_cols=["days_since_activity"])
    dead_stock_aging = _dead_stock_aging(dead_stock_df, dead_stock_days)

    value_segment_skus = _compute_value_segments(
        merged, value_tier_a_pct, value_tier_b_pct, overstock_days
    )
    value_segments = _value_segment_summary(value_segment_skus)

    # --- trend series, one point per imported report ---
    per_report = all_entries.groupby("report_id").agg(
        value=("value", "sum"),
        sales=("sales", "sum"),
        units=("closing_stock", "sum"),
        skus=("sku", "nunique"),
        brands=("brand", "nunique"),
    )
    reports_ordered = reports.merge(per_report, on="report_id")
    labels = [
        _period_label(r["period_start"].date(), r["period_end"].date())
        for _, r in reports_ordered.iterrows()
    ]
    top_brand_names = list(top_brands_by_value["brand"].head(5))
    # One pass over all_entries for all 5 brands together, rather than one
    # full-table scan per brand — matters once history spans years of
    # imported reports.
    by_brand_report = (
        all_entries[all_entries["brand"].isin(top_brand_names)]
        .groupby(["brand", "report_id"])["sales"]
        .sum()
    )
    brand_units_sold: dict[str, list[float]] = {
        brand: [
            float(by_brand_report.get((brand, rid), 0.0)) for rid in reports_ordered["report_id"]
        ]
        for brand in top_brand_names
    }

    trend = TrendSeries(
        labels=labels,
        period_ends=[r["period_end"].date().isoformat() for _, r in reports_ordered.iterrows()],
        inventory_value=[round(float(v), 2) for v in reports_ordered["value"]],
        units_sold=[round(float(v), 2) for v in reports_ordered["sales"]],
        top_brands=top_brand_names,
        brand_units_sold=brand_units_sold,
        units_on_hand=[round(float(v), 0) for v in reports_ordered["units"]],
        sku_counts=[int(v) for v in reports_ordered["skus"]],
        brand_counts=[int(v) for v in reports_ordered["brands"]],
    )

    meta = HistoryMeta(
        company=latest["company"],
        location=latest["location"],
        earliest_period_start=reports.iloc[0]["period_start"].date(),
        latest_period_end=latest["period_end"].date(),
        report_count=len(reports),
        trailing_days=trailing_days,
        trailing_window_gaps=trailing_window_gaps,
    )

    return InventorySummary(
        meta=meta,
        total_skus=len(merged),
        total_brands=merged["brand"].nunique(),
        total_value=float(merged["value"].sum()),
        total_units=float(merged["closing_stock"].sum()),
        status_counts=status_counts,
        status_values=status_values,
        top_brands_by_value=top_brands_by_value,
        top_skus_by_value=top_skus_by_value,
        top_skus_by_sales=top_skus_by_sales,
        out_of_stock=subset("out_of_stock", "value"),
        # Fewest days of cover first: the most urgent item goes at the top. It
        # used to be sorted descending like the value-ranked lists, which put
        # the 0.3-days-left item at the bottom of the Excel exports (the web
        # UI re-sorts client-side, so only the downloads showed it).
        low_stock=subset("low_stock", "days_of_cover", ascending=True),
        dead_stock=dead_stock_df,
        overstock=subset("overstock", "value"),
        dead_stock_aging=dead_stock_aging,
        value_segments=value_segments,
        value_segment_skus=value_segment_skus,
        trend=trend,
        enriched=merged,
    )


class StatusHistoryPoint(TypedDict):
    as_of: str  # ISO date — the report's period_end, i.e. when this stock was counted
    label: str
    status_counts: dict[str, int]  # every status in STATUS_ORDER, zeros included
    status_values: dict[str, float]
    total_skus: int
    total_value: float
    total_units: float
    # The sales pace behind low/overstock/healthy covered fewer days than
    # trailing_days_target, because there wasn't that much history yet as of
    # this point. Statuses are still computed, just from a shorter window.
    short_sales_window: bool
    # Less than dead_stock_days of imported history before this point, so
    # nothing *could* have been flagged dead yet. The dead_stock count here is
    # a floor, not a real measurement.
    dead_stock_unmeasurable: bool


def display_date(d: date | str) -> str:
    """Returns e.g. "1 Oct 2026": how a calendar date is written in messages people
    read — the same format the pages use (fmtIsoDate). Takes a date or an
    ISO string (as stored in the database)."""
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d.day} {d.strftime('%b %Y')}"


def _as_of_label(period_end: date) -> str:
    """Chart label for a point: "Aug 2026" for a report ending on a month's
    last day, "9 Aug 2026" for one ending mid-month (a partial month), so a
    partial latest point doesn't read as if it were the whole month."""
    if (period_end + pd.Timedelta(days=1)).month != period_end.month:
        return period_end.strftime("%b %Y")
    return f"{period_end.day} {period_end.strftime('%b %Y')}"


def status_history(
    all_entries: pd.DataFrame,
    trailing_days_target: int = TRAILING_DAYS_TARGET,
    dead_stock_days: int = DEAD_STOCK_DAYS,
    low_stock_days: int = LOW_STOCK_DAYS,
    overstock_days: int = OVERSTOCK_DAYS,
    value_tier_a_pct: float = VALUE_TIER_A_PCT,
    value_tier_b_pct: float = VALUE_TIER_B_PCT,
) -> list[StatusHistoryPoint]:
    """How the dashboard's status breakdown (and its on-hand totals) looked
    at each past month: one point per calendar month, oldest first.

    Each point is summarize_history()'s own classification
    (_classify_snapshot) run over only the reports that existed as of that
    month's last report, as if it were the latest import. Deliberately not a
    separate re-implementation of the status rules: that would be a second
    copy of the classification to keep in sync, and the moment the two
    drifted the history chart's latest point would stop matching the
    dashboard right above it. Sharing the code makes the latest point
    identical by construction (it's run on the exact same all_entries).
    Only the classification runs per month, not the leaderboards, tables,
    value segments and trend summarize_history builds on top of it.

    Re-judged with *today's* thresholds, not whatever Settings said back
    then (which isn't recorded anywhere): a consistent yardstick across the
    whole chart, but not a record of what the dashboard showed at the time.

    One point per calendar month (the latest report ending in that month),
    not one per report: under daily-cadence uploads that would be hundreds
    of full summarize_history() runs for a chart that only needs to show the
    month-to-month shape.
    """
    if all_entries.empty:
        return []
    reports = (
        all_entries[["report_id", "period_start", "period_end"]]
        .drop_duplicates("report_id")
        .sort_values(["period_end", "period_start"])
    )
    month_ends = reports.groupby(reports["period_end"].dt.to_period("M"))["period_end"].max()
    earliest_start = reports["period_start"].min()
    latest_end = reports["period_end"].max()
    # value_tier_a_pct/value_tier_b_pct are accepted (callers pass every
    # setting) but don't affect a status, so they aren't used here.

    points: list[StatusHistoryPoint] = []
    for as_of in month_ends.sort_values():
        # The final point uses all_entries itself rather than a filtered
        # copy, so it's not just equal to the live dashboard's summary but
        # computed from the very same frame.
        entries = (
            all_entries if as_of == latest_end else all_entries[all_entries["period_end"] <= as_of]
        )
        snap = _classify_snapshot(
            entries, trailing_days_target, dead_stock_days, low_stock_days, overstock_days
        )
        merged = snap.merged
        status_counts = merged["status"].value_counts().to_dict()
        status_values = merged.groupby("status")["value"].sum().to_dict()
        points.append(
            {
                "as_of": as_of.date().isoformat(),
                "label": _as_of_label(as_of.date()),
                "status_counts": {st: int(status_counts.get(st, 0)) for st in STATUS_ORDER},
                "status_values": {
                    st: round(float(status_values.get(st, 0.0)), 2) for st in STATUS_ORDER
                },
                "total_skus": len(merged),
                "total_value": round(float(merged["value"].sum()), 2),
                "total_units": round(float(merged["closing_stock"].sum()), 0),
                "short_sales_window": snap.trailing_days < trailing_days_target,
                "dead_stock_unmeasurable": (as_of - earliest_start).days + 1 < dead_stock_days,
            }
        )
    return points


def search_skus(
    enriched: pd.DataFrame,
    query: str,
    limit: int = 50,
    aliases: dict[str, list[str]] | None = None,
) -> list[dict]:
    """Case-insensitive substring search across every *current* SKU — brand
    or name — not scoped to any one status bucket. Unlike the per-tab search
    boxes on the dashboard (which only filter within whichever action-list
    table is already embedded on the page — out-of-stock/low-stock/
    dead-stock/overstock), this covers every SKU including "healthy" ones,
    which aren't embedded anywhere on the page at all.

    ``aliases`` (current name -> earlier names, from identity.Resolution)
    makes an item findable by a name it no longer goes by.
    """
    q = query.strip().lower()
    if len(q) < 2:
        return []
    mask = enriched["brand"].str.lower().str.contains(q, na=False, regex=False) | enriched[
        "sku"
    ].str.lower().str.contains(q, na=False, regex=False)
    if aliases:
        by_old_name = {name for name, old in aliases.items() if any(q in o.lower() for o in old)}
        mask |= enriched["sku"].isin(by_old_name)
    matches = enriched[mask].sort_values("value", ascending=False).head(limit)
    return [
        {
            "brand": r["brand"],
            "sku": r["sku"],
            "status": r["status"],
            "closing_stock": float(r["closing_stock"]),
            "value": round(float(r["value"]), 2),
            "days_of_cover": format_days_of_cover(r["days_of_cover"]),
        }
        for _, r in matches.iterrows()
    ]


def _pair_renames_via_catalog(
    vanished_rows: dict[str, dict], new_rows: dict[str, dict], alias_map: dict[str, str]
) -> tuple[list[dict], set[str], set[str]]:
    """Pair a vanished name with a new name only when the item catalog has
    recorded an actual code-anchored rename between exactly those two names
    (see db.get_name_change_map) — not a text-similarity guess. Same code
    means definitely the same item, so this never merges two genuinely
    different products (e.g. two different strengths of the same drug) the
    way a similarity score alone could.

    This means a rename only gets recognized once the item list has been
    re-uploaded *after* the POS system's own rename — until then, "XYZ 10G"
    and "XYZ 10GM" show up as an unresolved vanished/new pair, same as any
    other churn. That's expected, not a bug: there's no code in the monthly
    stock statement itself to resolve it any earlier.

    Returns (likely_pairs, paired_vanished_names, paired_new_names).
    """
    paired_vanished: set[str] = set()
    paired_new: set[str] = set()
    pairs = []
    for v_name in vanished_rows:
        n_name = alias_map.get(v_name)
        if n_name is None or n_name not in new_rows or n_name in paired_new:
            continue
        paired_vanished.add(v_name)
        paired_new.add(n_name)
        pairs.append(
            {
                "brand": new_rows[n_name]["brand"],
                "old_name": v_name,
                "new_name": n_name,
                "closing_stock": new_rows[n_name]["closing_stock"],
                "value": new_rows[n_name]["value"],
            }
        )
    # Name as the tie-breaker: these come out of sets, whose order changes
    # every time the app starts — equal values would otherwise reorder (and
    # swap which ones make a capped list) from one run to the next.
    pairs.sort(key=lambda p: (-p["value"], p["old_name"]))
    return pairs, paired_vanished, paired_new


def find_sku_churn(
    all_entries: pd.DataFrame, alias_map: dict[str, str] | None = None, limit: int = 50
) -> dict:
    """SKU names that appeared or disappeared between the two most recently
    imported reports — after pairing off names the item catalog confirms are
    the same code renamed (see _pair_renames_via_catalog), so a "(NON)" tag
    toggling or a unit respelled after a fresh item-list upload doesn't read
    as "1 new + 1 vanished" forever.

    What's left after pairing is the actual trigger for "go check your item
    list": a genuinely new or discontinued-looking name, unrelated to
    anything on the other side, shows up here directly — without needing
    the catalog at all — the catalog only helps *resolve* it once flagged.
    Deliberately scoped to the latest two reports, not all-time history:
    churn from three years ago was already noticed (or wasn't) three years
    ago, and re-flagging it forever would just be noise.
    """
    empty = {
        "new_skus": [],
        "new_total": 0,
        "vanished_skus": [],
        "vanished_total": 0,
        "likely_renames": [],
        "renames_total": 0,
        "previous_period_end": None,
    }
    if all_entries.empty:
        return empty

    # Tiebroken on period_start too, matching summarize_history's own
    # "latest report" ordering (see _select_trailing_reports) — otherwise
    # two reports sharing a period_end could compare as the wrong "latest
    # two", surfacing false new/vanished SKUs.
    period_ends = (
        all_entries[["report_id", "period_start", "period_end"]]
        .drop_duplicates()
        .sort_values(["period_end", "period_start"])
    )
    if len(period_ends) < 2:
        return empty

    latest_id, previous_id = period_ends.iloc[-1]["report_id"], period_ends.iloc[-2]["report_id"]
    latest = all_entries[all_entries["report_id"] == latest_id]
    previous = all_entries[all_entries["report_id"] == previous_id]

    latest_skus = set(latest["sku"])
    previous_skus = set(previous["sku"])
    new_names = latest_skus - previous_skus
    vanished_names = previous_skus - latest_skus

    def _row_map(df: pd.DataFrame, names: set[str]) -> dict[str, dict]:
        subset = df[df["sku"].isin(names)]
        return {
            r["sku"]: {
                "brand": r["brand"],
                "closing_stock": float(r["closing_stock"]),
                "value": round(float(r["value"]), 2),
            }
            for _, r in subset.iterrows()
        }

    new_rows = _row_map(latest, new_names)
    vanished_rows = _row_map(previous, vanished_names)
    rename_pairs, paired_vanished, paired_new = _pair_renames_via_catalog(
        vanished_rows, new_rows, alias_map or {}
    )

    def _rows(rows: dict[str, dict], names: set[str]) -> list[dict]:
        items = sorted(
            ({"sku": name, **rows[name]} for name in names), key=lambda r: (-r["value"], r["sku"])
        )  # name breaks ties — see _pair_renames_via_catalog
        return items[:limit]

    true_new = new_names - paired_new
    true_vanished = vanished_names - paired_vanished
    return {
        "new_skus": _rows(new_rows, true_new),
        "new_total": len(true_new),
        "vanished_skus": _rows(vanished_rows, true_vanished),
        "vanished_total": len(true_vanished),
        "likely_renames": rename_pairs[:limit],
        "renames_total": len(rename_pairs),
        "previous_period_end": period_ends.iloc[-2]["period_end"].date().isoformat(),
    }


def find_unmatched_skus(enriched: pd.DataFrame, catalog_names: set[str], limit: int = 100) -> dict:
    """Currently-stocked SKUs whose name doesn't appear anywhere in the item
    catalog (product_name or long_name, exact match after stripping) —
    scoped to the *current* snapshot only, same as every other action list
    in this app. A non-empty result means either the item list export is
    stale (re-export it from the POS system) or the item genuinely isn't in
    the master catalog yet — either way, it's a name the catalog can't
    vouch for.

    Returns ``{"total": N, "items": [...]}`` — ``total`` is the *true* count
    (so the UI can say "632 SKUs don't match" even when only the top `limit`,
    by value, are actually listed) and ``items`` is that display-capped list.

    Matched the way the item list actually stores names (catalog_name_keys):
    it cuts product names to 25 characters, so a longer stock-statement name
    is found by its first 25. Comparing whole names exactly reported 721
    "unmatched" SKUs on real data where only 82 really were.
    """
    if not catalog_names or enriched.empty:
        return {"total": 0, "items": []}
    known = {str(n).strip().upper() for n in catalog_names}
    mask = ~enriched["sku"].map(lambda s: any(k in known for k in catalog_name_keys(s)))
    unmatched = enriched[mask].sort_values("value", ascending=False)
    items = [
        {
            "brand": r["brand"],
            "sku": r["sku"],
            "closing_stock": float(r["closing_stock"]),
            "value": round(float(r["value"]), 2),
        }
        for _, r in unmatched.head(limit).iterrows()
    ]
    return {"total": int(mask.sum()), "items": items}


def find_import_gaps(reports: pd.DataFrame) -> ImportGaps:
    """Look for gaps in monthly coverage across every imported report.

    ``reports`` needs ``period_start``/``period_end`` columns (e.g.
    ``db.list_reports()``'s output). Returns two views of the same question
    ("is there a stretch of time nothing was imported for?"):

    - ``missing_months`` — the coarse, calendar-month headline: a month with
      *zero* reports overlapping it at all (a report counts as covering a
      month if its period overlaps that month at all, not just if it starts
      there — so one wide report spanning several months correctly covers
      all of them).
    - ``coverage_gaps`` — the precise day-level view: the gap between when
      one report's period ends and the next one's begins. This is what
      actually catches a boundary gap that doesn't line up with whole
      calendar months — exactly the shape of the real incident that
      motivated this function (193 SKUs' worth of stock going untracked
      across a financial-year rollover).
    """
    if reports.empty:
        return {"missing_months": [], "coverage_gaps": []}

    ordered = reports.sort_values("period_start").reset_index(drop=True)
    starts = pd.to_datetime(ordered["period_start"])
    ends = pd.to_datetime(ordered["period_end"])

    coverage_gaps = []
    covered_until = ends.iloc[0]
    for i in range(1, len(ordered)):
        if starts.iloc[i] > covered_until + pd.Timedelta(days=1):
            gap_start = covered_until + pd.Timedelta(days=1)
            gap_end = starts.iloc[i] - pd.Timedelta(days=1)
            coverage_gaps.append(
                {
                    "gap_start": gap_start.date().isoformat(),
                    "gap_end": gap_end.date().isoformat(),
                    "days": (gap_end - gap_start).days + 1,
                }
            )
        covered_until = max(covered_until, ends.iloc[i])

    months = pd.period_range(starts.min().to_period("M"), ends.max().to_period("M"), freq="M")
    missing_months = []
    for m in months:
        month_start, month_end = m.start_time, m.end_time
        overlaps = ((starts <= month_end) & (ends >= month_start)).any()
        if not overlaps:
            missing_months.append(month_start.strftime("%b %Y"))

    return {"missing_months": missing_months, "coverage_gaps": coverage_gaps}


def sku_history(all_entries: pd.DataFrame, sku: str) -> list[dict]:
    """Every imported period's figures for one specific SKU, oldest first.

    Matched on ``sku`` alone, not brand — a SKU's brand label can change
    over time (see _compute_dead_stock's docstring), and this should still
    show its full history across that rename, not just what happened under
    whichever brand label the caller passed in.
    """
    rows = all_entries[all_entries["sku"] == sku].sort_values(["period_end", "period_start"])
    return [
        {
            "label": _period_label(r["period_start"].date(), r["period_end"].date()),
            "period_end": r["period_end"].date().isoformat(),
            "opening_stock": float(r["opening_stock"]),
            "purchase": float(r["purchase"]),
            "sales": float(r["sales"]),
            "closing_stock": float(r["closing_stock"]),
            "value": float(r["value"]),
            # The rest of the period's movements — what explains a Returned
            # status (other_issue) or numbers that don't add up — and that
            # balance itself, by the same rule as the data-quality check.
            "purchase_free": float(r["purchase_free"]),
            "other_receipt": float(r["other_receipt"]),
            "sales_free": float(r["sales_free"]),
            "other_issue": float(r["other_issue"]),
            "balance_diff": round(float(_stock_balance_diff(r)), 2),
        }
        for _, r in rows.iterrows()
    ]


def brand_history(all_entries: pd.DataFrame, brand: str) -> list[dict]:
    """Every imported period's totals for one specific brand, oldest first."""
    rows = all_entries[all_entries["brand"] == brand]
    per_report = (
        rows.groupby("report_id")
        .agg(
            value=("value", "sum"),
            sales=("sales", "sum"),
            period_start=("period_start", "first"),
            period_end=("period_end", "first"),
        )
        .sort_values(["period_end", "period_start"])
    )
    return [
        {
            "label": _period_label(r["period_start"].date(), r["period_end"].date()),
            "period_end": r["period_end"].date().isoformat(),
            "value": round(float(r["value"]), 2),
            "units_sold": round(float(r["sales"]), 2),
        }
        for _, r in per_report.iterrows()
    ]


# Rows that are logically impossible, not just unusual — worth surfacing so a
# bad source export doesn't silently skew totals or trend charts. This is
# purely informational: nothing here changes what gets imported or how it's
# classified, since we have no way to know the *correct* value, only that
# something's off. A tiny negative value very close to zero (floating-point
# noise from the source spreadsheet's own cost calculations) isn't flagged —
# only when the magnitude is large enough to plausibly matter.
_VALUE_NOISE_FLOOR = 0.01  # rupees

# Same idea for the stock-flow balance check below: opening + purchased -
# sold should equal closing, but a little slack is needed for the source
# spreadsheet's own rounding. Checked against this app's real data (255k
# rows): the balance holds exactly for all but two rows, both off by a full
# 5 units — a real discrepancy, not noise — so this tolerance only needs to
# be wide enough to swallow true floating-point rounding, not real errors.
_STOCK_BALANCE_TOLERANCE = 0.5  # units


def _stock_balance_diff(entries):
    """opening + purchased (paid + free + other receipts) - sold (paid +
    free + other issues) - closing. Zero when the period's numbers actually
    balance; works on either a full DataFrame (vectorized, for filtering)
    or a single row (for the per-row message below) — the arithmetic is
    identical either way.
    """
    return (
        entries["opening_stock"]
        + entries["purchase"]
        + entries["purchase_free"]
        + entries["other_receipt"]
        - entries["sales"]
        - entries["sales_free"]
        - entries["other_issue"]
        - entries["closing_stock"]
    )


def _quality_checks(row: pd.Series) -> list[str]:
    issues = []
    if row["closing_stock"] > 0 and row["value"] < -_VALUE_NOISE_FLOOR:
        issues.append("Positive stock but negative value")
    if row["closing_stock"] < 0:
        issues.append("Negative closing stock")
    if row["opening_stock"] < 0:
        issues.append("Negative opening stock")
    if row["sales"] < 0:
        issues.append("Negative sales (possibly a return)")
    balance_diff = _stock_balance_diff(row)
    if abs(balance_diff) > _STOCK_BALANCE_TOLERANCE:
        issues.append(
            f"Opening + purchased - sold doesn't balance to closing stock (off by {balance_diff:+.1f})"
        )
    return issues


def find_data_quality_issues(all_entries: pd.DataFrame) -> list[dict]:
    """Scan every imported row for impossible combinations, most recent first."""
    balance_diff = _stock_balance_diff(all_entries)
    candidates = all_entries[
        ((all_entries["closing_stock"] > 0) & (all_entries["value"] < -_VALUE_NOISE_FLOOR))
        | (all_entries["closing_stock"] < 0)
        | (all_entries["opening_stock"] < 0)
        | (all_entries["sales"] < 0)
        | (balance_diff.abs() > _STOCK_BALANCE_TOLERANCE)
    ]
    out = []
    for _, r in candidates.sort_values("period_end", ascending=False).iterrows():
        for issue in _quality_checks(r):
            out.append(
                {
                    "brand": r["brand"],
                    # The name as it is in the source file — after renamed
                    # items are joined up (identity.apply), "sku" may be the
                    # item's newer name, which isn't what the file says.
                    "sku": r["source_sku"]
                    if "source_sku" in r and pd.notna(r["source_sku"])
                    else r["sku"],
                    "period_label": _period_label(r["period_start"].date(), r["period_end"].date()),
                    "period_end": r["period_end"].date().isoformat(),
                    "issue": issue,
                    "opening_stock": float(r["opening_stock"]),
                    "purchase": float(r["purchase"]),
                    "sales": float(r["sales"]),
                    "closing_stock": float(r["closing_stock"]),
                    "value": round(float(r["value"]), 2),
                }
            )
    return out
