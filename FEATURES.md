# Feature log

Every feature the app has, and how to pull one back out if it breaks.

## How features ship (and how to recall one)

The pharmacy's copy runs whatever is on GitHub's `main`: `update.bat`/
`update.command` do `git reset --hard origin/main`. So each feature lands on
`main` as exactly **one merge commit**, which makes it removable on its own:

1. Build it on its own branch, `feature/<name>`, branched from `main`.
2. Merge with `git merge --no-ff feature/<name>` (always a real merge commit,
   never a fast-forward) and tag that merge commit `merged/<name>`:
   `git tag -a merged/<name> -m "<one line>"`. (Not the branch's own name —
   a tag and a branch sharing a name makes git call it "ambiguous".)
3. Add a row to the table below with the merge hash.

**To recall a broken feature** while everything else keeps working:

```bash
git revert -m 1 <merge hash>     # adds a new commit undoing just that feature
git push                         # then run update.bat on the pharmacy PC
```

**To bring it back once fixed:** a reverted merge can't simply be merged
again, because git considers those commits already in `main`. Revert the revert
first, then merge the fix on top:

```bash
git switch feature/<name>          # or recreate it: git switch -c feature/<name> merged/<name>^2
# ...commit the fix on the branch...
git switch main
git revert <hash of the "Revert ..." commit>
git merge --no-ff feature/<name>
```

Rules that keep this safe:

- **Never rewrite `main`** (no force-push, no rebasing it). A revert has to
  reach the pharmacy as an ordinary new commit.
- **Note any database change.** The SQLite database (`db/`) isn't in git,
  so reverting code doesn't undo a schema change it made. A feature marked
  "DB change: yes" needs its own rollback plan before it ships.
- **Before merging,** the full test suite passes, and reverting the merge on
  a throwaway branch also leaves the test suite passing.

## Features

| Feature | Merged | Merge commit | Tag | DB change |
|---|---|---|---|---|
| Everything up to and including the file-lock/update-banner work (see below) | before this log | `fdb32bd` | `baseline-2026-10-01` | — |
| Value segments download: "Download all (Excel)" + per-tile CSV on the Dashboard | 2026-10-01 | `bc383a8` | `merged/value-segment-export` | No |
| History popups: month-by-month chart + table for each status row and the on-hand KPI tiles | 2026-10-01 | `e333cec` | `merged/status-history` | No |
| Fix: rescan uses the most recently saved of two overlapping files, and stops re-importing both every time | 2026-10-01 | `7f73c05` | `merged/partial-period-supersede` | No schema change (see below) |
| Browser-tab icon (no more /favicon.ico 404) | 2026-10-01 | `cb3e0c2` | `merged/favicon` | No |
| Every page fits phone width (top bar wraps; status rows stack; Reports tables scroll in place) | 2026-10-01 | `485fd79` | `merged/mobile-nav` | No |
| Data-quality warning on Reports can be dismissed | 2026-10-01 | `e47e0ce` | `merged/dismiss-data-quality` | No |
| Renamed items: join up history across name changes; review uncertain renames | 2026-10-01 | `9cab877` | `merged/sku-identity` | New table (see below) |
| Overstock only once a product has been around for `overstock_days` | 2026-10-01 | `a521356` | `merged/overstock-min-age` | No |
| Dead stock: any real stock arrival resets the clock, not only paid purchases | 2026-10-01 | `ebd193b` | `merged/dead-stock-arrivals` | No |
| Renamed items: changed pack size/strength never suggested; long-name/prefix codes need same spelling | 2026-10-01 | `bebab11` | `merged/review-skip-size-changes` | No |
| Review page + top-bar tab with count badge | 2026-10-01 | `07cb4b7` | `merged/review-page` | No |
| Review keyboard shortcuts (depends on review page) | 2026-10-01 | `c5ee3db` | `merged/review-shortcuts` | No |
| KPI tiles: change since last month, short amounts | 2026-10-01 | `ce1cc1b` | `merged/kpi-tiles` | No |
| Dashboard: Download all lists (Excel) | 2026-10-01 | `9e5d5f7` | `merged/excel-all-lists` | No |
| Dashboard: stale-data notice (>35 days) | 2026-10-01 | `f796fd3` | `merged/stale-data-banner` | No |
| Value segments: share of stock value per tile | 2026-10-01 | `b4435e6` | `merged/segment-value-share` | No |
| Reminder to upload a fresh item list when older than the latest report | 2026-10-01 | `a857b79` | `merged/item-list-reminder` | New table (see below) |
| Rescan recognises the item list instead of rejecting it | 2026-10-01 | `3d24439` | `merged/rescan-item-list` | No |
| Dated item list copies (last 6 months); rescan imports a newer list (depends on rescan fix) | 2026-10-01 | `f4a731d` | `merged/item-list-archive` | No |
| Split webapp.py into focused modules (no behaviour change; everything below builds on it) | 2026-10-01 | `6d2efe6` | `merged/split-webapp` | No |
| Fix: a bad or locked item list no longer aborts a rescan | 2026-10-01 | `4759ead` | `merged/rescan-item-list-robust` | No |
| Fix: "not in your item list" allows for the 25-character cut-off (721 → 82) | 2026-10-01 | `215e9f1` | `merged/unmatched-truncated-names` | No |
| Fix: CLI import reports bad files in plain English | 2026-10-01 | `b34a85d` | `merged/cli-import-errors` | No |
| Fix: low stock must be fewer days than overstock | 2026-10-01 | `6f3c756` | `merged/settings-threshold-order` | No |
| Fix: data quality shows the source file's name | 2026-10-01 | `9698746` | `merged/quality-issue-source-names` | No |
| Fix: non-Latin filenames; wrong-upload-box message | 2026-10-01 | `839c239` | `merged/upload-names-and-wrong-box` | No |
| Fix: stable order for equal values (no reshuffle between runs) | 2026-10-01 | `1817cf3` | `merged/stable-tie-order` | No |
| Fix: calendar dates shown from their text (no day-early dates) | 2026-10-01 | `23fbfe9` | `merged/date-display` | No |
| Faster imports: parsers work on whole columns (~5x faster rescans) | 2026-10-01 | `1f225a1` | `merged/fast-parsers` | No |
| Tests no longer write into the app's real logs/error.log | 2026-10-01 | `55acb28` | `merged/tests-isolated-logs` | No |
| Fix: imports stay inside the caller's transaction (no mid-import commit) | 2026-12-01 | `043714e` | `merged/db-transactions` | No |
| Fix: low stock listed most urgent first in the Excel downloads | 2026-12-01 | `18aac29` | `merged/low-stock-order` | No |
| Fix: overlapping files saved in the same second stop re-importing on every rescan | 2026-12-01 | `66250cc` | `merged/equal-mtime-overlap` | No |
| Fix: error text in the details popup and the standalone dashboard title escaped | 2026-12-01 | `fae61d9` | `merged/html-escaping` | No |
| Fix: item list on either sheet, kept under its real extension, 422 on duplicate codes, read once | 2026-12-01 | `5fcfa90` | `merged/item-list-upload` | No |
| Fix: dead-stock aging tiles start at the dead-stock threshold | 2026-12-01 | `a56d21a` | `merged/dead-stock-aging` | No |
| Fix: Settings accepts whole numbers only; page checks low < overstock, shows local time | 2026-12-01 | `9ecd7b4` | `merged/settings-validation` | No |
| Fix: renamed-item grouping tries every earlier name; no pairing on a missing brand | 2026-12-01 | `65e0072` | `merged/identity-pairing` | No |
| Fix: CSV carriage returns, CLI `--open` link, period tie-breaks | 2026-12-01 | `be2fee1` | `merged/small-backend` | No |
| Fix: table sort with blanks, live theme colours, search order, Review search box | 2026-12-01 | `5a47666` | `merged/ui-polish` | No |
| Faster: `db.connect()` 26 ms → 0.2 ms | 2026-12-01 | `1d5cc2d` | `merged/fast-connect` | No |
| Faster: Review decisions ~1 s → ~2 ms; data cache locked, summary built lazily | 2026-12-01 | `d0a9e33` | `merged/review-clicks` | No |
| Faster: status history runs only the classification (3.7 s → 2.5 s) | 2026-12-01 | `48e1deb` | `merged/status-history-classify` | No |
| Faster: Dashboard 4.5 MB → 1.9 MB; segment rows on demand and paged | 2026-12-01 | `d0c899d` | `merged/dashboard-payload` | No |
| Faster: data loading and name grouping (cold dashboard 2.0 s → 1.4 s) | 2026-12-01 | `2198cfb` | `merged/faster-loads` | No |
| Fix: uploads survive every way Windows refuses the save (WinError 5); diagnosis shown on screen | 2026-12-01 | `81dd9e0` | `merged/upload-replace` | No |
| Fix: upload fallbacks follow-ups (upload-time fingerprint, copy-and-swap, warning row) | 2026-12-01 | `86f4ee6` | `merged/upload-replace-followups` | No |
| Design: WCAG AA contrast on every page in both themes; link-buttons, header cursor, chart ticks, download icon | 2026-12-01 | `eee99d6` | `merged/contrast-visual` | No |
| Design: one date format, one table style, one table-button style; copy matches the rules | 2026-12-01 | `e0dc871` | `merged/ui-consistency` | No |
| Design: keyboard and accessibility (dialog stack, search arrows, focus rings), two-line status rows, phone layout | 2026-12-01 | `97733f5` | `merged/keyboard-a11y` | No |
| SKUs open their history from Reports and Review; brand opens from the SKU popup | 2026-12-01 | `153a5a9` | `merged/clickable-skus` | No |
| Test fix: focus-ring guard checks membership (don't revert on its own) | 2026-12-01 | `e346a74` | `merged/focus-ring-test` | No |
| Dashboard: "Your move" counts open their own list | 2026-12-01 | `f5b61db` | `merged/move-strip-links` | No |
| Dashboard: dead-stock aging tiles filter the Dead stock list | 2026-12-01 | `085007a` | `merged/aging-filter` | No |
| SKU popup: free/other/returned movements, mark where a period doesn't add up | 2026-12-01 | `944e6ba` | `merged/sku-detail-movements` | No |
| Standalone dashboard: header cursor and short chart ticks match the web app | 2026-12-01 | `9836021` | `merged/standalone-parity` | No |
| Fix: SKU popup titled with the resolved item; brand for unstocked items; standalone aging note | 2026-12-01 | `c840121` | `merged/sku-popup-followups` | No |
| Fix: Review keyboard decisions never dropped; saves queue in the background | 2026-12-02 | `8643cd3` | `merged/review-keyboard-queue` | No |
| Fix: Review ignores a stale tab reply; nav bar waits for the leave prompt | 2026-12-02 | `448a91c` | `merged/review-queue-polish` | No |
| Dead stock: Excel with the staff's notes (expiry, supplier, category); upload them back | 2026-12-02 | `316dca9` | `merged/dead-stock-notes` | New table (see below) |
| Dead stock notes: "Dead since" month, "Needs notes" column; review fixes | 2026-12-03 | `0da5e91` | `merged/dead-since-needs-notes` | No schema change |

### Dead since / Needs notes — `feature/dead-since-needs-notes`

Recall: `git revert -m 1 0da5e91` (revert this before `316dca9` if
recalling both: it builds on it)

Recall order for the whole notes feature (checked): `git revert -m 1
bb29719` (README and comment updates, which touch the same lines), then
`0da5e91`, then `316dca9`. Reverting `316dca9` without `bb29719` first
conflicts in `db.py` and `item_notes.py`. `0da5e91` alone reverts cleanly.

- New "Dead since" column on Excel with notes: the month the item became
  dead stock, i.e. its last sale or stock arrival plus the dead-stock
  threshold (same reckoning as Days dead, so it moves if Settings
  changes). Items with nothing since the history starts read
  "by <month>" (46 on the live data), since only a bound is known. The
  cell is still a date either way, so it sorts and filters.
- "Needs notes: Yes" replaces "List status: Newly added / Carried over".
  "Newly added" suggested only items new this month, but most of the
  rows needing notes had been dead for months.
- Review fixes:
  - An upload folds an item's stored names into one row under its
    current name, so an old name mentioned again can't bring back older
    notes.
  - The "not in any report" count covers only rows that were stored.
  - Removed an unreachable CSV branch.
- No schema change: the folding works on the existing `item_notes` rows.

### Dead stock notes — `feature/dead-stock-notes`

Recall: `git revert -m 1 316dca9`

- The pharmacy fills in EXPIRY (an item near expiry has to wait until it
  expires to go back as expired), SUPPLIER (who it goes back to) and
  Category (cosmetic, medicine…) on each month's Dead stock list. They
  had been giving an AI last month's file plus the new one to carry the
  notes across.
- Dashboard → Dead stock tab:
  - **↓ Excel with notes** is the whole list (same columns as Export CSV)
    with every recorded note filled in, plus a "List status" column.
    Items with nothing noted yet are "Newly added" and highlighted
    (now a "Needs notes" column, see above).
  - **↑ Upload notes** takes the filled-in file back. It reads any sheet
    with a SKU column and at least one of EXPIRY / SUPPLIER / Category
    (or August's "EXP, COS, MEDI"), so the August and September files
    load as they are.
- "Newly added" means nothing noted, not "missing from last month's
  file". The September file also had an Overstock sheet nobody filled in;
  counting those rows as done hid 681 items that still needed notes.
- Notes are stored under the name as written and matched to items through
  the name grouping, so renamed items keep them (70 rows on the live data
  that an exact-name match would lose). A later upload wins field by
  field; a blank cell never erases a note.
- Endpoints: `GET /api/dead-stock/notes.xlsx`, `POST /api/dead-stock/notes`.
- Touches `item_notes.py` (new), `routes/notes.py` (new), `db.py`,
  `templates/dashboard.html`; tests in `tests/test_dead_stock_notes.py`.
- **DB change:** new table `item_notes`, nothing else reads it. Reverting
  leaves the table and its notes in place, unused; the previous code
  runs fine against it (checked). Re-landing picks the notes up again.

### Review queue polish — `fix/review-queue-polish`

Recall: `git revert -m 1 448a91c` (revert this before `8643cd3` if
recalling both: it builds on it)

- Two quick tab clicks fetched the lists twice. If the older reply landed
  last, it cleared decisions just made from the screen (the saves still
  went through). Only the latest fetch is shown now.
- Leaving the Review page while saves were still running started the top
  progress bar before the "Leave site?" prompt, and choosing Stay left it
  frozen. A page now reports unsaved work through `window.hasUnsavedWork`,
  and `base.html` asks first. The bar starts only when the page really
  unloads.
- Touches `templates/review.html`, `templates/base.html`. Checked in a
  headless browser; the leave-prompt and stale-reply checks fail on the
  previous `main`.

### Review keyboard queue — `fix/review-keyboard-queue`

Recall: `git revert -m 1 8643cd3`

- Pharmacy feedback: deciding 10 renames by keyboard saved only 2. Each
  decision waited for the server before the highlight moved on, and keys
  pressed during the wait were ignored. With a 1 s server, 10 presses of M
  saved 3; now all 10 are saved.
- A decision shows at once with "Saving…" and the highlight moves straight
  on. Saves go out one at a time, in order, so M then U on a row stays
  undone. A failed save puts the row back, drops later decisions on that
  row, and names the item in the error.
- Switching tabs waits for unsaved decisions; leaving the page with some
  still unsaved asks first. Holding a key and double-clicking a button no
  longer decide twice.
- The Review page sets the nav badge from its own list and no longer calls
  `/api/review-count` (it regroups every name and held up saves). Other
  pages are unchanged. `DataCache._lock` is unchanged.
- Touches `templates/review.html`, `templates/base.html`. Checked in a
  headless browser (1 s server delay, failures injected); no unit tests,
  since the change is all page script.

### Design audit, 2026-12-01: section 4 features

The four ideas picked from the audit's workflow section, each checked in
headless Chrome on real data (19 checks in scratchpad `uifeat.py`).

- **Clickable SKUs** `153a5a9`: rows in New and vanished, Data quality
  and Unmatched SKUs on Reports, and both names in every Review pair,
  open the SKU's history. The SKU popup's brand opens the brand.
  `/api/sku-detail` now resolves a name as it appeared in a file to the
  item it's joined under; those names used to get "No history found".
- **"Your move" links** `f5b61db`: each count opens its own tab.
- **Aging filter** `085007a`: a dead-stock aging tile narrows the Dead
  stock list (and its Export CSV) to that range. Buckets carry
  `min_days`/`max_days`.
- **SKU popup movements** `944e6ba`: Free in/out, Other in, Returned /
  other out columns when the item has them, and a mark on periods whose
  numbers don't add up.

**Revert order:** `f5b61db`, `085007a` and `944e6ba` each revert on their
own. To revert `153a5a9`, revert `944e6ba` first. Don't revert
`e346a74` on its own: it only fixes a test, and reverting it brings
back the brittle check that fails.

### Design audit, 2026-12-01: sections 1–3

The audit's bugs and inconsistencies were checked against the code first.
Every contrast ratio was confirmed, plus three it missed: the Overstock
badge, and the primary button's hover in light mode and its resting state
in dark mode. Each branch was checked in headless Chrome on real data,
with before/after screenshots and the browser checks
(scratchpad `uitest.py`, `contrast.py`, `uia11y.py`).

- **Contrast** `eee99d6`: measured text below 4.5:1 went from 433 elements
  to 0 across all five pages in both themes. The status colours stay
  fills; text uses `--status-*-text` and `--on-status-*`.
  `tests/test_colour_contrast.py` checks every pairing from the tokens.
- **Consistency** `e0dc871`: all on-screen and server-message dates read
  "1 Oct 2026"; one `data-table` style (`.table-text` for text lists);
  `.btn-sm` for table actions; corrected dead-stock copy; redundant header
  links removed (Reports keeps "View dashboard").
- **Keyboard and accessibility** `97733f5`: Escape closes only the top
  popup; Tab is trapped in dialogs, and focus returns to what opened them;
  arrow keys work in search; focus rings everywhere; blurbs sit under the
  status names; phone layout fixes.

**Revert order** (each was tested against the final `main`):
`97733f5` and `86f4ee6` each revert on their own. To revert `e0dc871`,
revert `97733f5` first. To revert `eee99d6`, revert `97733f5`, then
`e0dc871`. The upload fix `81dd9e0` is under all of them: revert
`97733f5`, `e0dc871`, `eee99d6` and `86f4ee6` first, in that order.

### Upload save fallbacks — `fix/upload-replace` (`81dd9e0`)

The pharmacy couldn't upload any stock statement. Every try, even after a
restart, failed with "[WinError 5] Access is denied" when moving the staged
`.upload-*.xls` into `uploads\2627\`, while the item list saved fine.
`save_staged_file` (web_helpers.py) now tries, in order: skip the move if
the destination already has the same bytes; clear Read-only on the
destination; the rename (with the usual retries); and, if nothing is at the
destination yet, copy the file instead. If all of those fail, the month is
imported anyway, with a warning on the upload's line that the file wasn't
kept. That warning, and any remaining error, shows what was checked
(`destination exists / read-only, folder writable, upload readable`), and
`logs/error.log` records the details, including which fallback a successful
save needed. So the next screenshot from the pharmacy identifies the cause.
A different file at the destination that can't be replaced is still an
error and is never copied over. Tests: `tests/test_upload_save_fallbacks.py`
(each Windows refusal emulated). To revert, see the design-audit revert order above.

### Code audit, 2026-12-01: 10 fixes, 5 speed-ups

The 2026-12-01 audit's findings were each checked against the code and
real data first, and fixed on their own branch. Every fix has a
regression test that fails on the code before it. Browser-side fixes were
also checked in headless Chrome on real data (20 checks). Every page and
export was diffed against the real database before and after each merge;
the only changes are the intended ones. 307 → 380 tests.

**Revert order.** Each one reverts on its own (tested against the final
`main`), with two exceptions. Revert `5fcfa90` (item list) before `043714e`
(transactions), because the item list's 422-on-duplicate-code relies on
the rollback that `043714e` makes work. Revert `2198cfb` (faster loads)
before `65e0072` (identity pairing), because they touch neighbouring lines
in `identity.py`.

- **Transactions** `043714e`: `DataFrame.to_sql` committed the whole
  connection mid-import, so a later failure couldn't be rolled back.
  Inserts now use `executemany`. Exact-period replace also clears the old
  file's `watched_files` row.
- **Low stock order** `18aac29`: the Excel downloads listed the item with
  the fewest days of cover last.
- **Same-second files** `66250cc`: two overlapping files with equal mtimes
  replaced each other on every rescan. Ties now go to the later end date,
  then the longer period, then the filename.
- **Escaping** `fae61d9`: the details popup's error message and the CLI
  dashboard's `<title>`.
- **Item list** `5fcfa90`: `Sheet2` or the first sheet (as `is_item_list`
  accepts). The current list is saved as `item_catalog.xls` for an .xls
  upload. Duplicate codes give a 422. A rescan reads a new list once, and
  a list with 15+ columns is recognised. A fresh rescan of the real
  uploads folder gives identical results.
- **Aging tiles** `a56d21a`: with a threshold under 90 days, some dead
  stock fell into no tile.
- **Settings** `9ecd7b4`: true/false and 15.9 were saved as 1/0 and 15.
- **Identity** `65e0072`: grouping only tried each name against the
  first in its group. Blank brands paired with each other. A "separate"
  decision is respected in Reports' likely renames.
- **Small backend** `be2fee1`: `\r` in CSV cells; `--open` used a
  hand-built `file://` link (broken by spaces and Windows drive letters).
- **UI** `5a47666`: sorting by Brand with a blank brand threw. Colours now
  follow the light/dark toggle without a reload, and `--status-neutral`
  is defined for dark mode and the standalone dashboard. Stale top-bar
  search results no longer replace newer ones. The Review search box is no
  longer rebuilt on every keystroke. *Check on the pharmacy PC:* Edge and
  Chrome both support CSS variables in SVG, but this was tested only in
  Chrome on the Mac.
- **Speed** `1d5cc2d`, `d0a9e33`, `48e1deb`, `d0c899d`, `2198cfb`: see
  the table above. The Dashboard now fetches a value-segment tile's rows
  from the new `/api/value-segments` endpoint when it's clicked.

### Code audit, 2026-10-01 — restructure, 8 fixes, faster imports

Found by reading every module, hitting every page/endpoint in three
database states (empty, one report, real data) with good and bad input,
profiling, and checking statuses/segments SKU by SKU against an independent
reference implementation. Each fix has a regression test that fails on the
old code.

**Revert order.** Everything below builds on the restructure, so it can only
be reverted after all of them. Two pairs must also be reverted in order:
`1817cf3` (stable order) before `215e9f1` (item-list check — they share a
test file), and `1f225a1` (fast parsers) before `839c239` (upload fixes —
neighbouring code in parser.py). All others revert on their own.

- **Restructure** `6d2efe6` — `git revert -m 1 6d2efe6` (last). `webapp.py`
  (~1,400 lines, every route nested in `create_app`) split into
  `datacache.py`, `web_helpers.py` and `routes/` (pages, settings,
  inventory, review, imports, exports). Route bodies moved verbatim, endpoint
  names unchanged; every page/endpoint's output on real data byte-identical.
- **Rescan robustness** `4759ead` — an item list that failed to import
  (e.g. duplicate code) or whose copy hit a file lock aborted the whole
  rescan; now that file is reported and the rest import.
- **Item-list check** `215e9f1` — "SKUs not in your item list" compared
  whole names, but the item list cuts names to 25 characters: 721 reported,
  82 real. Rule shared with rename detection (`identity.catalog_name_keys`).
- **CLI import** `b34a85d` — a bad file printed a traceback; now the plain
  message.
- **Settings order** `6f3c756` — low stock ≥ overstock was accepted (nothing
  could be healthy); now refused, in Settings and the CLI.
- **Data-quality names** `9698746` — issues showed an item's merged (newer)
  name, not the name in the file. Latent on current data.
- **Uploads** `839c239` — a non-Latin filename was rejected as "not
  .xls/.xlsx"; a file in the wrong upload box gave a cryptic error.
- **Stable order** `1817cf3` — equal values reordered between app starts
  (set order), changing which items made capped lists.
- **Dates** `23fbfe9` — report periods showed a day early on computers
  behind UTC ("31 Mar" for "1 Apr"); calendar dates now formatted from their
  text by one shared `fmtIsoDate()` (replacing four copies). India-time
  output unchanged.
- **Fast parsers** `1f225a1` — row-by-row parsing was ~1.8s per statement;
  column operations are ~11x faster with identical output on all 17 real
  files. Rescan reads each file once. Fresh 17-file rescan 35.4s → 6.5s.
  An item-list row without a code is now skipped instead of keyed "nan".

### Rescan recognises the item list — `fix/rescan-item-list`

Recall: revert `feature/item-list-archive` **first** (it builds on this),
then `git revert -m 1 3d24439`.

- Rescan used to parse `uploads/item_catalog.xlsx` as a stock statement and
  list it under "Files rejected". It now recognises an item list by its
  "Item List as on" banner (any filename) and records it as status
  `item_list`, which isn't a rejection. An unchanged file previously
  rejected is re-checked, so the old false entry clears itself.
- Tests: `tests/test_sync_item_list.py`.

### Item list archive — `feature/item-list-archive`

Recall: `git revert -m 1 f4a731d`

- Each item list that becomes current is also kept as
  `uploads/item_lists/<FY>/item_list_<date>.<ext>`; only the last 6 months
  (183 days back from the newest list's date) are kept. The cleanup only
  deletes files matching that name pattern under `item_lists/`.
- Rescan imports an item list found anywhere in `uploads/` if it's newer
  than the current one (copies it to `item_catalog.xlsx`, archives it);
  older or undated lists are noted, never imported.
- Tests: `tests/test_item_list_archive.py`.

### Item list reminder — `feature/item-list-reminder`

Recall: `git revert -m 1 a857b79`

- When the item list is older than the latest report: "Your item list is
  from 9 Aug and the latest report is 17 Aug. Upload a fresh one so renames
  are recognised automatically." — toast after a stock-statement upload,
  and an Import health row (counted as an issue) with an "Upload item list"
  button. Says so if no list was ever uploaded.
- DB: adds one-row table `item_catalog_info` holding the list's own "as on"
  date (written only after a successful upload; NULL if the file had none).
  Lists uploaded earlier fall back to their upload day. Reverting leaves the
  table unused — harmless.
- Tests: `tests/test_item_list_reminder.py`.

### Review list rules tightened — `fix/review-skip-size-changes`

Recall: `git revert -m 1 bebab11`

- A pair where a number was *replaced* (strength, pack size, count —
  "CLINDAC A GEL 20GM" → "30GM") is never suggested; one where a number was
  only added/removed still is. A code matched only via the item list's long
  name or 25-character cut-off merges automatically only with the same
  spelling (the item list has codes whose short and long names name
  different variants). Spelling match also tolerates a moved space next to
  a unit. The renamed-items export fills in brands for merged rows.
- Tests: `tests/test_identity.py`, `tests/test_sku_merges_api.py`.

### Review page — `feature/review-page`

Recall: revert `feature/review-shortcuts` **first** (it builds on this), then
`git revert -m 1 07cb4b7`.

- `/review` holds the renamed-items card (moved from Reports); a "Review"
  tab in the top bar shows the pending count (`GET /api/review-count`,
  fetched after page load). Import health links to it.

### Review keyboard shortcuts — `feature/review-shortcuts`

Recall: `git revert -m 1 c5ee3db`

- ↑/↓ or J/K move a highlighted row; M merge, N not the same, U undo;
  after a decision the cursor moves to the next undecided row. Ignored
  while typing or with a dialog open.

### KPI tiles — `feature/kpi-tiles`

Recall: `git revert -m 1 ce1cc1b`

- Each tile shows the change vs the last report ending in an earlier
  calendar month (`kpis_previous` in the payload, from new per-report
  totals in the trend series); the value tile reads "₹1.43 Cr" with the
  exact amount in its tooltip (`fmtINRShort` in base.html).
- Tests: `tests/test_kpi_tiles.py`.

### Download all lists — `feature/excel-all-lists`

Recall: `git revert -m 1 9e5d5f7`

- `GET /api/action-lists/export.xlsx`: Summary + one sheet per action list,
  every row; same workbook as the CLI's `--excel` (shared code).
- Tests: `tests/test_action_lists_export.py`.

### Stale-data notice — `feature/stale-data-banner`

Recall: `git revert -m 1 f796fd3`

- Dashboard notice when the latest import is more than `STALE_DATA_DAYS`
  (35) days old, by this computer's local date.
- Tests: `tests/test_stale_data_banner.py`.

### Segment value share — `feature/segment-value-share`

Recall: `git revert -m 1 b4435e6`

- Each value-segment tile adds "N% of stock value" (share of all nine).

### Renamed items — `feature/sku-identity`

Recall: `git revert -m 1 9cab877`

- New `identity.py` groups stock-statement names into items at load time;
  every analysis then sees one item under its latest name. Stored rows are
  never changed. Automatic only on: same item code (a code matched only on
  the item list's 25-character name cut-off also needs identical numbers),
  pharmacy tag differences ((NON), ZZ, (RECALL)), or identical spelling with
  stock carried over exactly. Different numbers/words are never automatic.
- Reports → **Renamed items** card: To review (approve/reject, 50 at a
  time), Merged automatically (split any), Your decisions (undo any).
  Search finds items by old names; SKU panel shows "Also listed as".
- "Returned" now judges "nothing sold" since the item got its current name,
  so a (NON)-tagged item sent back isn't shown as out of stock.
- DB: adds table `sku_merge_decisions` (CREATE IF NOT EXISTS). Reverting
  the code leaves it in place, unused — harmless; decisions come back if the
  feature is re-applied.
- Endpoints: `GET /api/sku-merges`, `POST /api/sku-merges`,
  `POST /api/sku-merges/undo`, `GET /api/sku-merges/export.csv`.
- Tests: `tests/test_identity.py`, `tests/test_sku_merges_api.py`.

### Overstock minimum age — `fix/overstock-min-age`

Recall: `git revert -m 1 a521356`

- Overstock requires the product's age (from the end of the first report it
  appears in) ≥ `overstock_days`; younger ones show Healthy. Products in the
  earliest report, or first appearing with opening stock, count as old.
  Value segments still call such a product Slow (pace, not age).
- Tests: `tests/test_overstock_min_age.py`.

### Dead stock counts real arrivals — `fix/dead-stock-arrivals`

Recall: `git revert -m 1 ebd193b`

- The dead-stock clock resets on a paid purchase, free/scheme units, or a
  transfer in larger than same-period returns/adjustments. Swaps (5 in, 5
  out) don't reset it.
- Tests: `tests/test_dead_stock_arrivals.py`.

### Verification (2026-10-01)

Action lists and Value segments were checked SKU by SKU against an
independent reference implementation of the documented rules, on real data
with saved settings and on the uploads data with defaults — every status,
action-list figure, status-bar total, value tier, movement and tile matched,
before and after these three changes.

### Dismissible data-quality warning — `feature/dismiss-data-quality`

Recall: `git revert -m 1 e47e0ce`

- Reports → Import health → data-quality warning gets **Dismiss**. It
  collapses to "N data quality issues dismissed · Show" and stops counting
  toward the header's issue badge; if it was the only issue, the badge turns
  green and reads "show dismissed" (click to bring it back).
- Remembered per browser (`localStorage` key `inv-quality-dismissed`), keyed
  to a fingerprint of the exact issue set from `/api/import-health`
  (`quality_issues.fingerprint`). A later import with a different set of
  issues brings the warning back automatically.
- Touches: `webapp.py` (`quality_issues_fingerprint`), `templates/reports.html`;
  tests in `tests/test_quality_dismiss.py`.

### Phone-width layout — `fix/mobile-nav`

Recall: `git revert -m 1 485fd79`

- Below 760px: the top bar wraps (brand + icon-only theme toggle, then nav,
  then full-width search) and isn't sticky; Dashboard status rows stack;
  Trends leaderboard hover tooltips are hidden; Reports tables scroll
  sideways inside a `.table-x` box. Desktop layout unchanged.
- Checked at 360/390/768/1280px on all four pages: no sideways page scroll.
- Touches: `templates/base.html`, `dashboard.html`, `trends.html`, `reports.html` (CSS,
  plus the `.table-x` wrapper around Reports tables).

### Browser-tab icon — `fix/favicon`

Recall: `git revert -m 1 cb3e0c2`

- Inline SVG (stacked boxes, accent teal) served at `/favicon.svg` and
  `/favicon.ico`, linked from `base.html`. Touches: `webapp.py`, `base.html`;
  tests in `tests/test_favicon.py`.

### Overlapping files on rescan — `fix/partial-period-supersede`

Recall: `git revert -m 1 7f73c05`

- "Newest upload wins" for overlapping periods now means most recently
  **saved** file (mtime), not alphabetically last. The older file is
  recorded in `watched_files` as status `superseded` (shown under Import
  health with the reason) and skipped on later scans; removing the winning
  report lets it back in. An already-wrong database repairs itself on the
  next rescan.
- DB: no schema change. Writes `superseded` rows to `watched_files`; code
  from before this fix just treats those as unchanged files, so a revert is
  safe.
- Touches: `db.py` (`find_newer_overlapping_source`), `sync.py`, `main.py`,
  `webapp.py`, `templates/reports.html` (rescan toast); tests in
  `tests/test_sync_overlapping_files.py`.

### History popups — `feature/status-history`

Recall: `git revert -m 1 e333cec`

- Dashboard → each status row (Out of stock … Returned) has a **History**
  button; the **Total SKUs**, **Inventory value on hand** and **Units on
  hand** tiles are clickable. Each opens a popup: chart(s) plus a by-month
  table with month-over-month change.
- Each month's point is `summarize_history()` re-run over only the reports
  imported by then (as if that month were the latest import), judged with
  *today's* Settings. The latest point is identical to the dashboard by
  construction (tested). Early months with under `trailing_days_target` days
  of sales or under `dead_stock_days` of history are marked "≈ approximate".
- One point per calendar month (that month's latest report). Computed on
  first request, then cached until data or Settings change (~3s cold for
  17 months on a Mac; the page pre-warms it in the background).
- Endpoint: `GET /api/status-history`.
- Touches: `analysis.py` (new `status_history`, existing code unchanged),
  `webapp.py`, `templates/dashboard.html`; tests in `tests/test_status_history.py`.

### Value segments download — `feature/value-segment-export`

Recall: `git revert -m 1 bc383a8`

- Dashboard → Value segments card: **Download all (Excel)** gives a workbook
  with a Summary sheet (9 tiles: SKUs, value, recommendation) plus one sheet
  per segment. The selected tile's list has its own **Export CSV**.
- Download columns: Brand, SKU, Closing stock, Value, Sold (trailing window),
  Days of cover, Days since activity.
- Endpoints: `GET /api/value-segments/export.xlsx`,
  `GET /api/value-segments/export.csv?tier=A|B|C&movement=fast|slow|non_moving`.
- Touches: `excel_export.py`, `webapp.py`, `templates/dashboard.html`;
  tests in `tests/test_value_segment_export.py`.

### Baseline (before this log)

These were built before the branch-per-feature workflow, so they can't be
recalled one at a time. `git checkout baseline-2026-10-01` gets back to this
exact state if ever needed.

- Import of stock statement `.xls`/`.xlsx` exports (upload, rescan of
  `uploads/`, CLI), with duplicate-period, overlap and reused-filename protection
- Dashboard: KPIs, stock-health breakdown, action lists (out of stock / low /
  dead / overstock) with search, sort and CSV export
- Dead-stock aging buckets
- Value segments (ABC tier × movement), 9 tiles with SKU lists
- Trends page: leaderboards and month-over-month charts
- SKU and brand detail panels; global SKU search
- Reports page: import health (coverage gaps, rejected files, SKU churn),
  item code list upload for rename detection
- Settings page: editable thresholds
- Data-quality checks
- Update-available banner; readable error messages with `logs/error.log`
- Windows/Mac install, run and update scripts
