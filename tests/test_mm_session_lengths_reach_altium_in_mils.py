# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""In a millimetre session a length the conversion did not know went to
Altium as mils, or came back in mils under ``length_units: mm``.

20 mm as the end of a row spread its parts over 20 mil; a default via was
40 mm; a 50 ohm limit became 1968.5. The arguments and replies are the
shapes the tools send and the scripts build.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent import lengths


def _in(tool, args, params=()):
    return lengths.args_in(tool, args, "mm", set(params) | set(args))


def _out(tool, reply):
    return lengths.reply_in(tool, reply, "mm")


def test_the_ends_of_a_row_of_parts():
    sent = _in("pcb_distribute_components",
               {"designators": "R1,R2", "axis": "x", "start": 2.54, "end": 25.4})
    assert (sent["start"], sent["end"]) == (100, 1000)
    back = _out("pcb_distribute_components", {"distributed": 2, "start": 100, "end": 1000})
    assert (back["distributed"], back["start"], back["end"]) == (2, 2.54, 25.4)


def test_the_first_pad_number_is_not_a_length():
    assert _in("pcb_renumber_pads", {"start": 3})["start"] == 3


def test_the_texts_of_a_placed_part():
    sent = _in("pcb_place_components", {"placements": [
        {"footprint": "R", "library_path": "a.PcbLib", "x": 2.54, "name_shown": True,
         "name_x": 5.08, "name_y": 0, "name_height": 1.27, "name_stroke": 0.254,
         "name_angle": 90, "comment_height": 2.54, "rotation": 45}]})["placements"][0]
    assert (sent["x"], sent["name_x"], sent["name_height"], sent["name_stroke"],
            sent["comment_height"]) == (100, 200, 50, 10, 100)
    assert (sent["name_angle"], sent["rotation"], sent["name_shown"]) == (90, 45, True)


def test_the_visible_grid():
    sent = _in("obj_set_grid", {"snap_grid": 1.27, "visible_grid": 2.54,
                                "visible_grid_on": True})
    assert (sent["snap_grid"], sent["visible_grid"], sent["visible_grid_on"]) == (50, 100, True)


@pytest.mark.parametrize("kind, sent", [("signal_impedance", 50), ("clearance", 1968.503937)])
def test_what_a_rule_limit_is_may_be_said_beside_the_items(kind, sent):
    out = _in("pcb_create_design_rule",
              {"rule_type": kind, "items": [{"name": "a", "value": 50}]},
              {"name", "value", "rule_type"})
    assert out["items"][0]["value"] == pytest.approx(sent)


def test_an_item_says_its_own_kind_over_the_one_beside():
    out = _in("pcb_create_design_rule",
              {"rule_type": "signal_impedance",
               "items": [{"name": "a", "rule_type": "clearance", "value": 0.254}]},
              {"name", "value", "rule_type"})
    assert out["items"][0]["value"] == 10


@pytest.mark.parametrize("units, size, hole", [("mm", 1.016, 0.508), ("mil", 40, 20)])
@pytest.mark.parametrize("many", [True, False])
def test_a_footprint_via_without_a_size(monkeypatch, units, size, hole, many):
    from eda_agent.tools import library
    sent: dict = {}

    class Bridge:
        async def send_command_async(self, command, params=None, **_):
            sent.update(params)
            return {"added": 1}

    class Tools:
        def __init__(self):
            self.by_name = {}

        def tool(self, *a, **k):
            return lambda fn: self.by_name.setdefault(k.get("name") or fn.__name__, fn)

        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    monkeypatch.setattr(library, "get_bridge", lambda: Bridge())
    tools = Tools()
    library.register_library_tools(tools)
    if many:
        asyncio.run(tools.by_name["lib_add_footprint_vias"]([{"x": 1, "y": 2}], units=units))
        got = dict(f.split("=") for f in sent["vias"].split(";"))
    else:
        asyncio.run(tools.by_name["lib_add_footprint_via"](1, 2, units=units))
        got = sent
    assert (float(got["size"]), float(got["hole_size"])) == (size, hole)


def test_the_copper_of_a_pour():
    ring = [[0, 0], [1000, 0], [1000, 500]]
    back = _out("pcb_get_pour_copper", {
        "holes": 3, "copper": [{"outlines": [ring], "holes": [ring], "area_sqmils": 7}]})
    mm = [[0, 0], [25.4, 0], [25.4, 12.7]]
    # At the top ``holes`` counts them.
    assert back["holes"] == 3
    assert back["copper"][0] == {"outlines": [mm], "holes": [mm], "area_sqmils": 7}


def test_the_outline_of_an_object_and_of_a_pour():
    back = _out("pcb_object_outline", {"objects": [{"outlines": [[[100, 200]]], "holes": []}]})
    assert back["objects"][0] == {"outlines": [[[2.54, 5.08]]], "holes": []}
    back = _out("pcb_get_pour_outline", {"corners": 4, "closing_vertex": [100, 200]})
    assert back["corners"] == 4 and back["closing_vertex"] == [2.54, 5.08]
    box = {"left": 0, "bottom": 100, "right": 1000, "top": 200}
    back = _out("pcb_grow_pour", {"index": 2, "bounds_before": box, "bounds_after": box})
    assert back["index"] == 2
    assert back["bounds_before"] == back["bounds_after"] == {
        "left": 0, "bottom": 2.54, "right": 25.4, "top": 5.08}


def test_the_relief_of_a_pad_keeps_its_angles():
    back = _out("pcb_pad_relief", {
        "size_x": 100, "size_y": 50, "pad_rotation": 90,
        "outline": [{"kind": "arc", "x": 100, "y": 0, "cx": 0, "cy": 0, "r": 100,
                     "a1": 90, "a2": 180}]})
    assert (back["size_x"], back["size_y"], back["pad_rotation"]) == (2.54, 1.27, 90)
    assert back["outline"][0] == {"kind": "arc", "x": 2.54, "y": 0, "cx": 0, "cy": 0,
                                  "r": 2.54, "a1": 90, "a2": 180}


@pytest.mark.parametrize("tool, keys", [
    ("pcb_snap_to_grid", ("old_x", "old_y", "new_x", "new_y", "grid_size")),
    ("pcb_trim_extend_track", ("old_x", "old_y", "new_x", "new_y")),
    ("pcb_scale", ("anchor_x", "anchor_y")),
    ("pcb_auto_position_text", ("name_x", "name_y", "comment_x", "comment_y")),
])
def test_positions_in_a_reply(tool, keys):
    back = _out(tool, {"parts": [{key: 100 for key in keys}]})
    assert back["parts"][0] == {key: 2.54 for key in keys}


def test_a_net_named_a1_is_matched_by_its_length_too():
    sent = _in("pcb_calc_length_match", {"lengths": {"a1": 25.4, "a2": 50.8, "b1": 25.4}})
    assert sent["lengths"] == {"a1": 1000, "a2": 2000, "b1": 1000}


def test_the_pad_read_before_its_spokes():
    back = _out("pcb_pad_relief_spokes", {"pad": {"x": 100, "size_x": 100, "size_y": 50}})
    assert (back["pad"]["size_x"], back["pad"]["size_y"]) == (2.54, 1.27)


def test_a_shared_limit_is_what_each_item_says_it_is():
    out = _in("pcb_create_design_rule",
              {"value": 50, "items": [{"name": "a", "rule_type": "signal_impedance"},
                                      {"name": "b", "rule_type": "clearance"},
                                      {"name": "c", "rule_type": "clearance", "value": 0.254}]},
              {"name", "value", "rule_type"})
    assert "value" not in out
    assert [i["value"] for i in out["items"]] == [50, pytest.approx(1968.503937), 10]
