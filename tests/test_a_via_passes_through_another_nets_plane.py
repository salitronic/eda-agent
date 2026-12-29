# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A via goes through the internal planes of other nets: Altium cuts the
antipad. The fan-out, the route and the drag refused every such via."""

from __future__ import annotations

from eda_agent.layout import copper_edit as ce
from eda_agent.layout.model import (
    Component, Layer, LayoutBoard, Pad, PadCopper, Region, Rule, Track, Via,
)

OUTLINE = [(0, 0), (1000, 0), (1000, 600), (0, 600)]


def _board() -> LayoutBoard:
    b = LayoutBoard(name="t", outline=OUTLINE,
                    layers=[Layer("TopLayer", "signal", 0),
                            Layer("InternalPlane1", "plane", 1, plane_net="GND"),
                            Layer("InternalPlane2", "plane", 2, plane_net="VCC"),
                            Layer("BottomLayer", "signal", 3)],
                    rules=[Rule("Clearance", "clearance", "All", "All", 1, True, {"gap": 6.0},
                                "Clearance Constraint (Gap=6mil) (All),(All)")])
    b.components.append(Component("R1", x=300, y=300))
    b.pads += [Pad("R1", "1", 280, 300, net="SIG", copper=[PadCopper("TopLayer", "rect", 10, 10)]),
               Pad("R1", "2", 320, 300, net="GND", copper=[PadCopper("TopLayer", "rect", 10, 10)])]
    b.regions += [Region("InternalPlane1", OUTLINE, [], "GND", "plane"),
                  Region("InternalPlane2", OUTLINE, [], "VCC", "plane")]
    return b


def test_a_ground_pad_is_fanned_out_through_the_supply_plane():
    out = ce.fanout(_board(), [1])
    assert out["skipped"] == []
    assert [(v["net"], v["low_layer"], v["high_layer"]) for v in out["vias"]] == [
        ("GND", "TopLayer", "BottomLayer")]


def test_a_signal_changes_layer_through_both_planes():
    out = ce.route_path(_board(), "SIG", {"x": 280, "y": 300, "layer": "TopLayer"},
                        [{"x": 200, "y": 300, "layer": "BottomLayer"}, {"x": 100, "y": 300}])
    assert len(out["vias"]) == 1 and out["clashes"] == []


def test_a_via_is_dragged_across_the_planes():
    b = _board()
    b.vias.append(Via(600, 300, 20, 10, "TopLayer", "BottomLayer", "SIG"))
    plan = ce.drag(b, via=0, dx=20)
    assert plan.refused == [] and plan.clashes == []


def test_copper_on_an_outer_layer_still_stops_the_via():
    b = _board()
    b.tracks.append(Track("BottomLayer", 100, 300, 300, 300, 10, "OTHER"))
    out = ce.route_path(b, "SIG", {"x": 280, "y": 300, "layer": "TopLayer"},
                        [{"x": 200, "y": 300, "layer": "BottomLayer"}])
    assert [c["with"] for c in out["clashes"]] == ["track OTHER"]


def test_a_track_drawn_on_a_plane_layer_still_clashes():
    # A line on a plane layer splits the plane; it is not a route.
    out = ce.route_path(_board(), "SIG", {"x": 200, "y": 300, "layer": "InternalPlane2"},
                        [{"x": 100, "y": 300}])
    assert [c["with"] for c in out["clashes"]] == ["plane VCC"]


def _split() -> LayoutBoard:
    """InternalPlane2 in two parts: VCC left of x=500, V5 right of it."""
    b = _board()
    b.regions[1:] = [
        Region("InternalPlane2", [(0, 0), (495, 0), (495, 600), (0, 600)], [], "VCC", "plane"),
        Region("InternalPlane2", [(505, 0), (1000, 0), (1000, 600), (505, 600)], [], "V5", "plane")]
    return b


def test_a_supply_via_is_not_dragged_off_its_own_part_of_a_split_plane():
    b = _split()
    b.vias.append(Via(450, 300, 20, 10, "TopLayer", "BottomLayer", "VCC"))
    assert [c["with"] for c in ce.drag(b, via=0, dx=150).clashes] == ["plane V5"]
    assert ce.drag(b, via=0, dx=-50).clashes == []


def test_a_supply_pad_is_fanned_out_onto_its_own_part():
    b = _split()
    b.pads[1] = Pad("R1", "2", 475, 300, net="VCC", copper=[PadCopper("TopLayer", "rect", 10, 10)])
    out = ce.fanout(b, [1])
    assert out["vias"] and all(v["x"] + 10 <= 505 - 6 for v in out["vias"])
    b.pads[1] = Pad("R1", "2", 475, 300, net="V5", copper=[PadCopper("TopLayer", "rect", 10, 10)])
    assert ce.fanout(b, [1], max_distance=15)["vias"] == []


def test_a_signal_still_passes_a_split_plane():
    b = _split()
    b.vias.append(Via(450, 300, 20, 10, "TopLayer", "BottomLayer", "SIG"))
    assert ce.drag(b, via=0, dx=150).clashes == []
