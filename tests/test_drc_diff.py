# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Offline checks for the full Altium batch DRC comparison."""
from __future__ import annotations

from html import escape
from pathlib import Path

import pytest

from eda_agent.export.drc_diff import compare_reports

UNROUTED = "Un-Routed Net Constraint ( (All) )"
ANTENNA = "Net Antennae (Tolerance=0mm) (All)"
CLEAR = "Clearance Constraint (Gap=0.1mm) (All),(All)"
A = "Pad U2-A1(10.000mm,12.000mm) on Top"
B = "Via (15.000mm,20.00mm) from Top to Bottom"
C = "Track (25.000mm,18.000mm)(25.000mm,22.000mm) on Inner-1"
D = "Pad J1-2(30.0mm,35.00mm) on Top"


def _pair(a, b, net="GND"):
    return f"Un-Routed Net Constraint: Net {net} Between {a} And {b}"


def _html(path, rules, *, board="Demo.PcbDoc", zoom=10, absolute=True):
    """Emit the summary and detail structures, including zero-count checks."""
    total = sum(len(rows) for rows in rules.values())
    summary, details = [], []
    for rule, rows in rules.items():
        name = escape(rule)
        summary.append(f'<tr><td class="column1"><a href="#ID">{name}</a></td>'
                       f'<td class="column2">{len(rows)}</td></tr>')
        if rows:
            details.append(f'<table><tr><th class="rule">{name}</th></tr>')
            for msg in rows:
                details.append(
                    f'<tr><td class="column1"><a href="dxpprocess://PCB:Zoom?'
                    f'Location1.X={zoom}mil|Location2.X=14mil|Location1.Y=8mil|'
                    f'Location2.Y=-2mil|Absolute={absolute}"><acronym>{escape(msg)}'
                    f'</acronym></a><br></td></tr>')
            details.append("</table>")
    path.write_text(
        f'<html><td>Filename:</td><td class="front_matter_column3">{board}</td>'
        f'<td class="DRC_summary_header_col1">Rule Violations:</td>'
        f'<td class="DRC_summary_header_col3">{total}</td><table>'
        f'<tr><th class="column1">Rule Violations</th></tr>{"".join(summary)}'
        f'<tr><td class="column1">Total</td><td class="column2">{total}</td></tr>'
        f'</table>{"".join(details)}</html>', encoding="utf-8")
    return str(path)


def test_compare_real_clean_report():
    path = str(Path(__file__).parent / "fixtures" / "drc_batch_report_clean.html")
    result = compare_reports(path, path)
    assert result["complete"] and result["same_rules"] and not result["warnings"]
    assert result["by_rule"] and result["before"]["total"] == 0
    assert result["changes"] == [] and not result["more"]


def test_multiset_counts_and_zoom_are_independent_of_paging(tmp_path):
    old = _html(tmp_path / "old.htm", {CLEAR: [], UNROUTED: [_pair(A, B)],
                                      ANTENNA: ["Net Antennae: " + C] * 35})
    new = _html(tmp_path / "new.html", {UNROUTED: [_pair(B, C), _pair(D, A, "DATA 1")],
                                       ANTENNA: ["Net Antennae: " + C], CLEAR: []})
    result = compare_reports(old, new, limit=1)
    assert result["complete"] and result["same_rules"]
    assert result["added"] == 2 and result["removed"] == 35 and result["unchanged"] == 1
    assert result["possible_repairings"] == 1 and result["suspected_new"] == 1
    assert result["more"] and len(result["changes"]) == 1
    first = result["changes"][0]
    assert first["paired_message"] == _pair(A, B)
    assert first["objects"] == [B, C] and first["nets"] == ["GND"]
    assert first["layers"] == ["Top", "Bottom", "Inner-1"]
    assert first["zoom_mils"] == [10, -2, 14, 8]
    assert (first["x_mils"], first["y_mils"]) == (12, 3)
    rules = {row["rule"]: row for row in result["by_rule"]}
    assert rules[ANTENNA]["delta"] == -34 and rules[CLEAR]["added"] == 0
    rest = compare_reports(old, new, offset=1)
    assert not rest["more"] and len(rest["changes"]) == 36
    assert rest["changes"][0]["classification"] == "suspected_new"
    assert rest["changes"][0]["nets"] == ["DATA 1"]
    assert all(c["status"] == "removed" for c in rest["changes"][1:])


def test_reversed_endpoints_and_zoom_margin_are_not_changes(tmp_path):
    old = _html(tmp_path / "a.html", {UNROUTED: [_pair(A, B)]})
    new = _html(tmp_path / "b.html", {UNROUTED: [_pair(B, A)]}, zoom=10.56)
    result = compare_reports(old, new)
    assert result["unchanged"] == 1 and not result["changes"]


def test_ambiguous_endpoint_is_not_paired_by_report_order(tmp_path):
    old = _html(tmp_path / "a.html", {UNROUTED: [_pair(A, B)]})
    new = _html(tmp_path / "b.html", {UNROUTED: [_pair(A, C), _pair(A, D)]})
    result = compare_reports(old, new)
    assert result["suspected_new"] == 2 and result["possible_repairings"] == 0


@pytest.mark.parametrize("replacement", [
    _pair(C, D), _pair(A, B, "GN D"), _pair(C, A.replace("Top", "Bottom")),
    _pair(A.replace("12.000", "12.001"), D),
])
def test_a_shared_net_alone_does_not_explain_a_new_connection(tmp_path, replacement):
    old = _html(tmp_path / "a.html", {UNROUTED: [_pair(A, B)]})
    new = _html(tmp_path / "b.html", {UNROUTED: [replacement]}, absolute=False)
    result = compare_reports(old, new)
    assert result["suspected_new"] == 1 and result["possible_repairings"] == 0
    assert result["changes"][0]["zoom_mils"] is None
    assert "x_mils" not in result["changes"][0]


def test_fallback_location_and_changed_rules_and_board_are_visible(tmp_path):
    msg = "Clearance Constraint: (Collision < 0.1mm) Between Pad A And Pad B"
    old = _html(tmp_path / "a.html", {CLEAR: [msg], ANTENNA: []})
    new = _html(tmp_path / "b.html", {CLEAR: [msg]}, board="Other.PcbDoc", zoom=12)
    result = compare_reports(old, new)
    assert not result["same_rules"] and len(result["warnings"]) == 2
    assert result["changes"][0]["message"] == msg
    assert result["added"] == result["removed"] == 1


@pytest.mark.parametrize("fault", ["truncated", "stopped", "missing", "wrong_rule"])
def test_untrustworthy_comparison_is_flagged(tmp_path, fault):
    path = tmp_path / "a.html"
    old = _html(path, {UNROUTED: [_pair(A, B)], CLEAR: []})
    text = path.read_text(encoding="utf-8")
    if fault == "truncated":
        text = text.split("</html>")[0]
    elif fault == "stopped":
        text = text.replace("</html>", "More than 1 violations detected, DRC was stopped</html>")
    elif fault == "missing":
        text = text.split('<th class="rule">')[0] + "</html>"
    else:
        text = text.replace(f'class="rule">{UNROUTED}', f'class="rule">{CLEAR}')
    new = tmp_path / "b.html"
    new.write_text(text, encoding="utf-8")
    result = compare_reports(old, str(new))
    assert not result["complete"] and result["warnings"]
    assert result["before"]["complete"] and not result["after"]["complete"]


def test_rejects_non_reports_and_invalid_pages(tmp_path):
    path = tmp_path / "a.html"
    path.write_text("<html>anything</html>", encoding="utf-8")
    with pytest.raises(ValueError, match="summary"):
        compare_reports(str(path), str(path))
    for page in [dict(limit=0), dict(offset=-1), dict(limit=0.5)]:
        with pytest.raises(ValueError, match="offset"):
            compare_reports(str(path), str(path), **page)
