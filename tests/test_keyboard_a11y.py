"""Keyboard and screen-reader basics in the shared page script (checked in
Chrome when written: stacked popups, focus trap/return, search arrows,
focus rings, confirm dialog, phone layout)."""

from pathlib import Path

PKG = Path(__file__).parent.parent / "src" / "gowri_proj"
BASE = (PKG / "templates" / "base.html").read_text()


def test_one_escape_handler_for_all_dialogs():
    # Each popup used to add its own Escape listener, so one key press
    # closed every stacked popup at once.
    assert "function onKey(e) { if (e.key === 'Escape') close(); }" not in BASE
    assert "const dialogStack = [];" in BASE
    assert BASE.count("trackDialog(") == 3  # definition + confirmDialog + openModal


def test_dialogs_are_announced_as_modal():
    assert "setAttribute('role', 'dialog')" in BASE and "setAttribute('aria-modal', 'true')" in BASE


def test_search_results_can_be_chosen_by_keyboard():
    assert "e.key === 'ArrowDown'" in BASE and "e.key === 'ArrowUp'" in BASE


def test_clickable_things_have_a_focus_ring():
    assert ".stat-tile-clickable,\n      .search-result-item, .health-action):focus-visible" in BASE


def test_status_rows_put_the_blurb_under_the_name():
    for page in [PKG / "templates" / "dashboard.html", PKG / "dashboard_template.html"]:
        html = page.read_text()
        assert '<span class="status-label"><span class="status-name">' in html
        assert 'class="move-strip-text"' in html
