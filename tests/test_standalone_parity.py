"""The standalone CLI dashboard matches the web app on two small details:
only sortable headers look clickable, and chart axes use short figures."""

from pathlib import Path

T = (Path(__file__).parent.parent / "src" / "gowri_proj" / "dashboard_template.html").read_text()


def test_only_sortable_headers_show_a_pointer():
    assert "font-weight: 600; cursor: pointer; user-select: none;" not in T
    assert "table.data-table th[data-key] { cursor: pointer; }" in T


def test_chart_axes_use_short_figures():
    assert "yFormat === fmtINR ? fmtINRShort" in T and "const fmtNumShort" in T
