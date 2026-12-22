# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Fan-out, a route through waypoints, a copper drag and the netlist diff,
on boards small enough to check by hand. Every board is synthetic."""

from __future__ import annotations

import math

from eda_agent.layout import copper_edit as ce
from eda_agent.layout.model import (
    Arc, Component, Layer, LayoutBoard, Pad, PadCopper, Rule, Track, Via,
)

GAP = 6.0
CLEARANCE = Rule("Clearance", "clearance", "All", "All", 1, True, {"gap": GAP},
                 f"Clearance Constraint (Gap={GAP:g}mil) (All),(All)")


def _square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _board() -> LayoutBoard:
    b = LayoutBoard(name="t", outline=_square(0, 0, 1000, 600),
                    layers=[Layer("TopLayer", "signal", 0), Layer("BottomLayer", "signal", 1)],
                    rules=[CLEARANCE])
    b.components.append(Component("R1", x=300, y=300))
    b.pads += [Pad("R1", "1", 280, 300, net="SIG", copper=[PadCopper("TopLayer", "rect", 10, 10)]),
               Pad("R1", "2", 320, 300, net="GND", copper=[PadCopper("TopLayer", "rect", 10, 10)])]
    return b


def _pad(b, label):
    return [i for i, p in enumerate(b.pads) if ce.pad_label(p) == label]


# -- fan-out -------------------------------------------------------------------

def test_the_via_goes_out_of_the_part_as_close_as_the_rules_allow():
    b = _board()
    out = ce.fanout(b, _pad(b, "R1-2"))
    assert not out["skipped"]
    v, t = out["vias"][0], out["tracks"][0]
    # Pad edge 5 + web 6 + via radius 10: away from R1-1, along +x.
    assert (v["x"], v["y"]) == (341.0, 300.0)
    assert (v["size"], v["hole_size"]) == (20.0, 10.0)
    assert (t["x1"], t["y1"], t["x2"], t["y2"]) == (320.0, 300.0, 341.0, 300.0)
    assert t["net_name"] == v["net"] == "GND" and t["layer"] == "TopLayer"


def test_a_blocked_spot_moves_the_via_and_it_still_clears_everything():
    b = _board()
    b.vias.append(Via(350, 300, 16, 8, "TopLayer", "BottomLayer", "OTHER"))
    out = ce.fanout(b, _pad(b, "R1-2"))
    v = out["vias"][0]
    assert (v["x"], v["y"]) != (341.0, 300.0)
    obs = ce.Obstacles(b)
    for it in ce.via_items(b, v["x"], v["y"], v["size"], "TopLayer", "BottomLayer", "GND"):
        assert obs.clashes(it) == []


def test_pads_already_joined_through_hole_or_netless_are_skipped_with_the_reason():
    b = _board()
    b.tracks.append(Track("TopLayer", 320, 300, 320, 360, 10, "GND"))
    b.pads.append(Pad("J1", "1", 600, 300, net="GND", hole=40,
                      copper=[PadCopper("TopLayer", "round", 60, 60),
                              PadCopper("BottomLayer", "round", 60, 60)]))
    b.pads.append(Pad("TP1", "1", 700, 300, net="", copper=[PadCopper("TopLayer", "round", 20, 20)]))
    out = ce.fanout(b, _pad(b, "R1-2") + _pad(b, "J1-1") + _pad(b, "TP1-1"))
    why = {s["pad"]: s["why"] for s in out["skipped"]}
    assert "already lands" in why["R1-2"]
    assert "through-hole" in why["J1-1"]
    assert "no net" in why["TP1-1"]
    assert out["vias"] == []


def test_two_pads_fanned_out_together_do_not_clash_with_each_other():
    b = _board()
    b.pads[0].net = "GND"
    out = ce.fanout(b, _pad(b, "R1-1") + _pad(b, "R1-2"))
    assert len(out["vias"]) == 2
    (a, c) = out["vias"]
    assert math.hypot(a["x"] - c["x"], a["y"] - c["y"]) >= a["size"]


def test_no_room_is_reported_with_what_blocks_it():
    b = _board()
    b.outline = _square(270, 290, 330, 310)
    out = ce.fanout(b, _pad(b, "R1-2"), max_distance=20)
    assert out["vias"] == []
    assert out["skipped"][0]["why"] == "no room within max_distance"
    assert out["skipped"][0]["blocked_by"]


def test_pads_are_selected_by_part_net_or_name():
    b = _board()
    assert ce.select_pads(b, designators=["R1"])[0] == [0, 1]
    assert ce.select_pads(b, nets=["gnd"])[0] == [1]
    assert ce.select_pads(b, designators=["R1"], nets=["GND"])[0] == [1]
    got, missing = ce.select_pads(b, pads=["R1-1", "U9-1"])
    assert got == [0] and missing == ["U9-1"]


# -- route through waypoints ---------------------------------------------------

def test_legs_are_straight_then_45_degrees_or_the_other_way_round():
    assert ce.legs((0, 0), (100, 40)) == [(60.0, 0), (100, 40)]
    assert ce.legs((0, 0), (100, 40), diagonal_first=True) == [(40.0, 40.0), (100, 40)]
    assert ce.legs((0, 0), (0, 50)) == [(0, 50)]
    assert ce.legs((0, 0), (30, -30)) == [(30, -30)]


def _angles(tracks):
    out = set()
    for t in tracks:
        a = math.degrees(math.atan2(t["y2"] - t["y1"], t["x2"] - t["x1"])) % 45
        out.add(round(min(a, 45 - a), 6))
    return out


def test_a_route_changes_layer_with_a_via_and_every_leg_is_on_45():
    b = _board()
    out = ce.route_path(b, "SIG", {"x": 280, "y": 300, "layer": "TopLayer"},
                        [{"x": 200, "y": 380, "layer": "BottomLayer"}, {"x": 100, "y": 395}])
    assert out["clashes"] == []
    assert _angles(out["tracks"]) == {0.0}
    assert [(v["x"], v["y"]) for v in out["vias"]] == [(200.0, 380.0)]
    assert {t["layer"] for t in out["tracks"]} == {"TopLayer", "BottomLayer"}
    assert out["tracks"][-1]["layer"] == "BottomLayer"


def test_a_route_through_another_nets_pad_is_reported_not_hidden():
    b = _board()
    out = ce.route_path(b, "SIG", {"x": 280, "y": 300}, [{"x": 400, "y": 300}])
    assert any("R1-2" in c["with"] for c in out["clashes"])


def test_a_route_on_an_unknown_net_or_layer_is_refused():
    b = _board()
    assert "no net" in ce.route_path(b, "NOPE", {"x": 0, "y": 0}, [{"x": 1, "y": 0}])["error"]
    assert "no copper layer" in ce.route_path(
        b, "SIG", {"x": 280, "y": 300}, [{"x": 280, "y": 350, "layer": "Mid9"}])["error"]


# -- drag ----------------------------------------------------------------------

def _routed():
    b = _board()
    b.tracks += [Track("TopLayer", 100, 100, 200, 100, 10, "A"),
                 Track("TopLayer", 200, 100, 200, 200, 10, "A"),
                 Track("BottomLayer", 200, 200, 300, 200, 10, "A")]
    b.vias.append(Via(200, 200, 20, 10, "TopLayer", "BottomLayer", "A"))
    return b


def test_a_dragged_via_takes_the_track_ends_on_it_with_it_on_every_layer():
    b = _routed()
    plan = ce.drag(b, via=0, dx=10, dy=0)
    assert plan.refused == [] and plan.clashes == []
    assert plan.vias == [{"index": 0, "net": "A", "from": [200.0, 200.0], "to": [210.0, 200.0]}]
    moved = {t["index"]: t["to"] for t in plan.tracks}
    assert moved == {1: [200.0, 100.0, 210.0, 200.0], 2: [210.0, 200.0, 300.0, 200.0]}


def test_a_dragged_track_takes_its_via_and_both_neighbours():
    b = _routed()
    plan = ce.drag(b, track=1, dx=-20, dy=0)
    assert plan.refused == []
    assert [v["to"] for v in plan.vias] == [[180.0, 200.0]]
    moved = {t["index"]: t["to"] for t in plan.tracks}
    assert moved[0] == [100.0, 100.0, 180.0, 100.0]
    assert moved[1] == [180.0, 100.0, 180.0, 200.0]
    assert moved[2] == [180.0, 200.0, 300.0, 200.0]


def test_a_drag_that_would_leave_copper_behind_is_refused():
    b = _routed()
    b.tracks.append(Track("TopLayer", 150, 150, 250, 250, 10, "A"))   # runs through the via
    assert "without ending" in ce.drag(b, via=0, dx=10).refused[0]
    b = _routed()
    b.tracks.append(Track("TopLayer", 150, 50, 150, 100, 10, "A"))    # ends partway along
    assert "partway" in ce.drag(b, track=0, dx=0, dy=10).refused[0]
    b = _routed()
    b.arcs.append(Arc("TopLayer", 200, 250, 50, 270, 360, 10, "A"))    # an arc from the via
    assert "arc" in ce.drag(b, via=0, dx=10).refused[0]
    b = _routed()
    b.pads.append(Pad("U1", "1", 200, 200, net="A", copper=[PadCopper("TopLayer", "rect", 30, 30)]))
    assert "lies under" in ce.drag(b, via=0, dx=10).refused[0]


def test_a_drag_into_another_net_is_reported_as_a_clash():
    b = _routed()
    plan = ce.drag(b, via=0, dx=120, dy=100)
    assert plan.refused == []
    assert any("R1-2" in c["with"] for c in plan.clashes)


def test_objects_are_found_by_position_either_way_round():
    b = _routed()
    assert ce.find_via(b, 200, 200) == [0]
    assert ce.find_track(b, 200, 100, 100, 100) == [0]
    assert ce.find_track(b, 200, 200, 300, 200, "TopLayer") == []


# -- netlist before and after --------------------------------------------------

def test_the_netlist_diff_names_renames_moves_and_single_pin_nets():
    before = ce.netlist_from_pins([
        {"component": "R1", "pin": "1", "net": "IN"}, {"component": "U1", "pin": "3", "net": "IN"},
        {"component": "R1", "pin": "2", "net": "MID"}, {"component": "C1", "pin": "1", "net": "MID"},
        {"component": "C1", "pin": "2", "net": "GND"}, {"component": "U1", "pin": "4", "net": "GND"},
    ])
    after = ce.netlist_from_pins([
        {"component": "R1", "pin": "1", "net": "VIN"}, {"component": "U1", "pin": "3", "net": "VIN"},
        {"component": "R1", "pin": "2", "net": "MID"},
        {"component": "C1", "pin": "1", "net": "GND"},
        {"component": "C1", "pin": "2", "net": "GND"}, {"component": "U1", "pin": "4", "net": "GND"},
    ])
    d = ce.netlist_diff(before, after)
    assert d["renamed"] == [{"from": "IN", "to": "VIN", "pins": 2}]
    assert d["moved_pins"] == [{"pin": "C1-1", "from": "MID", "to": "GND"}]
    assert d["removed_nets"] == [] and d["added_nets"] == []
    assert d["new_single_pin_nets"] == ["MID"]
    assert d["unchanged"] is False
    assert ce.netlist_diff(after, after)["unchanged"] is True


# -- pours -----------------------------------------------------------------------

def _poured(net="GND", kind="pour"):
    from eda_agent.layout.model import Region
    b = _board()
    b.regions.append(Region("TopLayer", _square(100, 100, 900, 500), [], net, kind))
    return b


def test_a_path_across_another_nets_pour_is_no_clash_and_names_it():
    """On a board poured before routing every path was refused, "clash with
    region GND"; Altium takes the pour back at the next repour."""
    out = ce.route_path(_poured(), "SIG", {"x": 280, "y": 300}, [{"x": 280, "y": 400}], width=8)
    assert out["clashes"] == []
    assert out["crosses_pours"] == [{"net": "GND", "layer": "TopLayer"}]


def test_copper_that_does_not_give_way_still_clashes_inside_a_pour():
    b = _poured()
    b.tracks.append(Track("TopLayer", 200, 350, 400, 350, 10, "OTHER"))
    out = ce.route_path(b, "SIG", {"x": 280, "y": 300}, [{"x": 280, "y": 400}], width=8)
    assert [c["with"] for c in out["clashes"]] == ["track OTHER"]
    fixed = ce.route_path(_poured(kind="copper"), "SIG", {"x": 280, "y": 300},
                          [{"x": 280, "y": 400}], width=8)
    assert fixed["clashes"] and fixed["crosses_pours"] == []


def test_the_nets_own_pour_is_not_named():
    out = ce.route_path(_poured("SIG"), "SIG", {"x": 280, "y": 300}, [{"x": 280, "y": 400}])
    assert out["clashes"] == [] and out["crosses_pours"] == []


def test_a_fanout_and_a_drag_name_the_pours_they_lie_on():
    b = _poured("SIG")
    out = ce.fanout(b, _pad(b, "R1-2"))
    assert out["vias"] and out["crosses_pours"] == [{"net": "SIG", "layer": "TopLayer"}]
    b.vias.append(Via(600, 300, 16, 8, "TopLayer", "BottomLayer", "GND"))
    plan = ce.drag(b, via=0, dx=50, dy=0)
    assert plan.clashes == [] and plan.crosses_pours == [{"net": "SIG", "layer": "TopLayer"}]


def test_a_pad_is_found_by_name_and_two_of_one_name_are_refused():
    b = _board()
    assert ce.pad_point(b, "r1.2") == ((320, 300), "") == ce.pad_point(b, "R1-2")
    assert ce.pad_point(b, "R9.1")[0] is None
    b.pads.append(Pad("R1", "2", 340, 300, net="GND", copper=[PadCopper("TopLayer", "rect", 10, 10)]))
    at, why = ce.pad_point(b, "R1.2")
    assert at is None and "320.0, 300.0" in why and "340.0, 300.0" in why


def _path_tool(monkeypatch, board):
    from eda_agent.tools import copper_edit as tool
    tools, sent = {}, []

    class _Mcp:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

    async def read(expect_file):
        return board, None

    async def place(bridge, expect_file, tracks, vias):
        sent.append((tracks, vias))
        return {"tracks": len(tracks)}

    async def focused(bridge, expect_file):
        return None

    monkeypatch.setattr(tool, "_read", read)
    monkeypatch.setattr(tool, "_place", place)
    monkeypatch.setattr(tool, "_still_focused", focused)
    monkeypatch.setattr(tool, "get_bridge", lambda: None)
    next(v for k, v in vars(tool).items() if k.startswith("register_"))(_Mcp())
    return tools["pcb_route_path"], sent


def test_the_tool_writes_across_a_pour_and_says_to_repour(monkeypatch):
    import asyncio
    call, sent = _path_tool(monkeypatch, _poured())
    out = asyncio.run(call("b", "SIG", {"pad": "R1.1"}, [{"x": 280, "y": 400}]))
    assert out["written"] is True and len(sent) == 1
    assert (sent[0][0][0]["x1"], sent[0][0][0]["y1"]) == (280.0, 300.0)
    assert "pcb_repour_polygons" in out["next_step"]


def test_a_path_that_clashes_counts_as_failed_in_a_list(monkeypatch):
    # Four refused paths read "succeeded: 4, failed: 0".
    import asyncio
    from eda_agent.tools.bulk import _failed
    call, sent = _path_tool(monkeypatch, _board())
    out = asyncio.run(call("b", "SIG", {"x": 280, "y": 300}, [{"x": 320, "y": 300}]))
    assert out["written"] is False and _failed(out) and sent == []
    assert "pad" in asyncio.run(call("b", "SIG", {}, [{"x": 1, "y": 1}]))["error"]
