# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Local screening against canned phase-II scoped pages only."""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.layout.window_check import check_window

FILE = r"D:\pcb\demo.PcbDoc"
TOP, MID, BOT = "TopLayer", "MidLayer1", "BottomLayer"
C = 10000


def _track(net, x1, y1, x2, y2, width=2, layer=TOP, **kw):
    return dict(k="track", net=net, layer=layer,
                v=[round(n * C) for n in (x1, y1, x2, y2, width)], bounds=None, **kw)


def _via(net, x, y, sizes=((TOP, 8), (BOT, 8))):
    return dict(k="via", net=net, layer="MultiLayer", bounds=None, low=TOP, high=BOT,
                v=[x * C, y * C, 8 * C, 2 * C], sizes=[[l, d * C] for l, d in sizes])


def _pad(net, x, y, shape="round", rotation=0):
    return dict(name="A1", comp="U1", net=net, x=x * C, y=y * C,
                rotation=rotation, layer=TOP, bounds=None,
                copper=[[TOP, shape, 8 * C, 4 * C, 0, 0, 0, False]])


class _Bridge:
    def __init__(self, copper, pads):
        self.rows = {"copper": copper, "pads": pads}
        self.calls = []

    async def send_command_async(self, cmd, params, timeout):
        assert cmd == "pcb.get_layout_model" and params["scope_version"] == "1"
        assert "nets" not in params and "bounds_only" not in params
        self.calls.append(params)
        section = params["section"]
        rows = self.rows[section]
        if section == "copper" and "kinds" in params:
            rows = [r for r in rows if r["k"] in params["kinds"].split(",")]
        start = int(params["offset"])
        stop = start + int(params["limit"])
        page = rows[start:stop]
        return {"scope_version": 1, "section": section, "units": "coord", "coord_per_mil": C,
                "file": FILE, section: page, "count": len(page), "more": stop < len(rows),
                "offset": start}


def _check(copper=(), pads=(), **kw):
    bridge = _Bridge(list(copper), list(pads))
    args = dict(bounds=[0, 0, 100, 100], clearance=4, min_width=2, expect_file=FILE)
    out = asyncio.run(check_window(bridge, **{**args, **kw}))
    return out, bridge.calls


def test_target_filter_keeps_foreign_neighbors_and_margin():
    out, calls = _check([_track("A B", 10, 99, 90, 99), _track("B", 0, 104, 100, 104),
                         _track("C", 10, 104, 90, 104)], nets=["a b", "Absent"])
    assert len(calls) == 2 and all(int(p["ymax"]) > 104 * C for p in calls)
    assert calls[1]["kinds"] == "track,arc,via,region,fill"
    assert out["summary"]["clearance_count"] == 2 and out["summary"]["short"] == 0
    assert out["unseen_nets"] == ["Absent"]
    row = out["findings"][0]
    assert row["gap_mils"] == 3 and row["net"] == "A B" and row["required_mils"] == 4
    assert out["partial"] and out["limitations"] and "passed" not in out


def test_crossing_halo_does_not_create_track_ends_or_remote_collisions():
    out, _ = _check([_track("A", -40, 20, 200, 20), _track("B", 150, 0, 150, 40)])
    assert out["summary"]["total"] == 0
    out, _ = _check([_track("A", -40, 20, 200, 20), _track("B", 50, -30, 50, 180)])
    assert out["summary"]["short"] == 1 and out["summary"]["dangling"] == 0
    assert out["findings"][0]["at"] == [50, 20]


def test_actual_diagonal_clearance_and_threshold_equality():
    out, _ = _check([_track("A", 0, 0, 80, 80), _track("B", 0, 8, 80, 88)])
    assert out["findings"][0]["gap_mils"] == pytest.approx(8 / 2**0.5 - 2)
    out, _ = _check([_track("A", 0, 0, 80, 0), _track("B", 0, 6, 80, 6)])
    assert out["summary"]["clearance_count"] == out["summary"]["width_count"] == 0


def test_via_stack_diameters_blind_span_and_pad_rotation():
    out, _ = _check([_via("A", 50, 50, [(TOP, 8), (MID, 4)]),
                     _track("B", 0, 56, 100, 56, layer=MID),
                     _track("C", 0, 50, 100, 50, layer=BOT)],
                    [_pad("D", 50, 60, "rect", rotation=90)], nets=["A"])
    assert out["summary"]["short"] == 0
    assert {f["layer"]: f["gap_mils"] for f in out["findings"]} == {TOP: 2, MID: 3}


def test_width_and_short_prioritized_when_output_capped():
    out, _ = _check([_track("A", 10, 10, 30, 10, width=1), _via("B", 25, 10)],
                    min_width=2, limit=1)
    s = out["summary"]
    assert (s["short"], s["width_count"], s["dangling"], s["total"], s["shown"]) == (1, 1, 2, 4, 1)
    assert out["truncated"] and out["findings"][0]["rule"] == "short"


def test_endpoint_joins_to_track_midpoint_and_same_net_pad():
    out, _ = _check([_track("A", -5, 50, 105, 50), _track("a", 30, 50, 30, 80),
                     _track("A", 70, 50, 70, 80)], [_pad("A", 30, 80)])
    assert out["summary"]["total"] == 1
    assert out["findings"][0]["rule"] == "dangling"
    assert out["findings"][0]["at"] == [70, 80]


def test_via_joins_only_layers_with_copper_and_missing_stack_is_reported():
    via = _via("A", 50, 50, sizes=[])
    out, _ = _check([via, _track("A", -1, 50, 50, 50),
                     _track("A", 50, 50, 120, 50, layer=BOT),
                     _track("A", 50, 50, 50, 110, layer=MID)])
    assert out["unsupported"] == {"missing_via_stack": 1}
    assert out["summary"]["dangling"] == 1
    assert out["findings"][0]["layer"] == MID


def test_clearance_margin_only_qualifies_neighbors_not_target_widths():
    out, _ = _check([_track("A", 20, 103, 70, 103, width=1)],
                    nets=["A"], clearance=4, min_width=5)
    assert not out["findings"] and out["unseen_nets"] == ["A"]


def test_poured_region_holes_are_empty_and_outline_is_not_copper():
    def ring(a, b):
        return [[x * C, y * C] for x, y in ((a, a), (b, a), (b, b), (a, b))]
    region = dict(k="region", layer=TOP, pts=ring(0, 100), holes=[ring(30, 70)],
                  net="", pour_net="GND", in_polygon=True, bounds=None)
    out, _ = _check([region, dict(region, k="polygon", holes=[]), _via("A", 50, 50)])
    assert out["summary"]["total"] == 0
    out, _ = _check([region, _via("A", 36, 50)])
    assert out["summary"]["clearance_count"] == 1 and out["findings"][0]["gap_mils"] == 2


def test_a_pour_at_exactly_the_clearance_is_not_a_finding():
    def pour(y):
        return dict(k="region", net="GND", layer=TOP, bounds=None, in_polygon=True,
                    pts=[[0, y], [100 * C, y], [100 * C, 60 * C], [0, 60 * C]])
    track = _track("A", 10, 20, 90, 20)     # its edge is at 21
    out, _ = _check([track, pour(25 * C - 1)])
    assert out["summary"]["clearance_count"] == 0
    out, _ = _check([track, pour(25 * C - 20)])
    assert out["summary"]["clearance_count"] == 1


def test_metric_session_converts_distances_and_navigation_but_never_counts():
    from eda_agent.lengths import reply_in

    out, _ = _check([_track("A", 0, 0, 100, 0), _track("B", 0, 4, 100, 4)], min_width=3)
    metric = reply_in("pcb_check_window", out, "mm")
    assert metric["summary"] == out["summary"]
    assert metric["summary"]["width_count"] == 2 and metric["summary"]["clearance_count"] == 1
    assert metric["findings"][0]["at"] == pytest.approx([1.27, 0.0508])
    assert metric["findings"][0]["gap_mm"] == pytest.approx(0.0508)


def test_unknown_shapes_are_flagged_and_non_copper_is_not_screened():
    out, _ = _check([_track("A", 30, 20, 30, 50, layer="TopOverlay"),
                     _track("A", 30, 20, 30, 50, keepout=True),
                     dict(k="arc", net="B", layer=TOP, bounds=None)],
                    [_pad("C", 40, 30, shape="custom")])
    assert out["unsupported"] == {"arc": 1, "pad_shape": 1}
    assert out["summary"]["total"] == 0


def test_all_pages_processed_even_when_findings_are_limited():
    mechanical = _track("", 0, 0, 5, 5, layer="Mechanical2")
    out, calls = _check([mechanical] * 10000 + [_track("A", 1, 2, 8, 2)], limit=1)
    assert [p["offset"] for p in calls if p["section"] == "copper"] == ["0", "10000"]
    assert out["summary"]["dangling"] == 2 and out["truncated"]


@pytest.mark.parametrize("kw", [
    {"bounds": []}, {"bounds": [2, 3, 0, 0]}, {"min_width": float("inf")},
    {"clearance": -1}, {"limit": 0}, {"nets": []}, {"nets": [" "]},
    {"expect_file": r"D:\board\other.PcbDoc"},
])
def test_bad_request_or_wrong_document_is_not_a_clean_result(kw):
    with pytest.raises(ValueError):
        _check(**kw)
