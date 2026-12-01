"""Grouping tries every earlier name, not only the first; unbranded items
aren't paired by a shared missing brand; and a "separate" decision also
stops the Reports page calling the pair a likely rename."""


import pandas as pd

from src.gowri_proj import db
from src.gowri_proj.identity import CodeLookup, find_handoffs, resolve
from tests.test_identity import _decisions, _entries, _row, _same


def test_tag_names_join_each_other_when_the_first_is_blocked():
    # "X TAB" shares a report with each of the others, so it can join
    # neither; "X TAB (NON)" and "ZZX TAB" never share one and are the
    # same name once the tags are removed.
    e = _entries(
        [_row("X TAB", 5, 5), _row("X TAB (NON)", 3, 0)],
        [_row("X TAB", 5, 5), _row("ZZX TAB", 0, 3)],
    )
    res = resolve(e)
    assert not _same(res, "X TAB", "X TAB (NON)")
    assert not _same(res, "X TAB", "ZZX TAB")
    assert _same(res, "X TAB (NON)", "ZZX TAB")


def test_same_code_names_join_each_other_when_the_first_is_kept_apart():
    e = _entries([_row("A NAME", 5, 5)], [_row("B NAME", 5, 5)], [_row("C NAME", 5, 5)])
    log = pd.DataFrame(
        [{"code": "K1", "old_name": "A NAME", "new_name": "B NAME"},
         {"code": "K1", "old_name": "B NAME", "new_name": "C NAME"}]
    )  # fmt: skip
    codes = CodeLookup(
        pd.DataFrame([{"code": "K1", "product_name": "C NAME", "long_name": None}]), log
    )
    decisions = _decisions(("A NAME", "B NAME", "separate"), ("A NAME", "C NAME", "separate"))
    res = resolve(e, codes, decisions)
    assert not _same(res, "A NAME", "B NAME")
    assert not _same(res, "A NAME", "C NAME")
    assert _same(res, "B NAME", "C NAME")


def test_unbranded_items_are_not_paired_with_each_other():
    e = _entries([_row("GONE THING", 4, 4, brand=None)], [_row("NEW THING", 4, 4, brand=None)])
    assert find_handoffs(e) == []


def test_separate_decision_removes_code_anchored_rename_from_churn(tmp_path):
    with db.connect(str(tmp_path / "t.db")) as conn:
        conn.executemany(
            "INSERT INTO item_name_changes (code, old_name, new_name) VALUES (?, ?, ?)",
            [("K1", "OLD A", "NEW A"), ("K2", "OLD B", "NEW B")],
        )
        db.set_merge_decision(conn, "NEW A", "OLD A", "separate")  # either order
        assert db.get_name_change_map(conn) == {"OLD B": "NEW B"}
