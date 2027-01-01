# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A key of a list item that no code reads refuses the call.

It was dropped, and the reply said added, applied or placed: a pad given
``x_mm`` landed at the origin at the default size, a part given ``x_mm`` at
0, 0. An entry left out for having no designator or footprint is named.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import library, pcb
from eda_agent.tools.list_keys import unread_keys


class _Tools:
    def __init__(self):
        self.by_name = {}

    def tool(self, *a, **k):
        def deco(fn):
            self.by_name[k.get("name") or fn.__name__] = fn
            return fn
        return deco

    def __getattr__(self, _name):
        return lambda *a, **k: (lambda fn: fn)


@pytest.fixture
def call(monkeypatch):
    sent = []

    class Bridge:
        async def send_command_async(self, command, params=None, **_):
            sent.append((command, params))
            return {"done": 1}

    monkeypatch.setattr(library, "get_bridge", lambda: Bridge())
    monkeypatch.setattr(pcb, "get_bridge", lambda: Bridge())
    # What a hand-drawn land needs before it is taken is not at issue here.
    monkeypatch.setattr(library, "_unchecked_lands", lambda *a, **k: None)
    tools = _Tools()
    library.register_library_tools(tools)
    pcb.register_pcb_tools(tools)

    def run(name, **args):
        return asyncio.run(tools.by_name[name](**args)), sent
    return run


PART = {"footprint": "R", "library_path": "a.PcbLib"}
CASES = [
    ("lib_add_footprint_pads", "pads", {"designator": "1", "x_mm": 1, "y_mm": 2}, "give x,"),
    ("lib_add_footprint_pads", "pads", {"designator": "1", "width": 24, "height": 30}, "width (did you mean x_size?)"),
    ("lib_add_footprint_tracks", "tracks",
     {"x1": 0, "y1": 0, "x2": 1, "y2": 0, "width_mm": 0.1}, "give width,"),
    ("pcb_import_placement", "placements", {"designator": "U1", "x_mils": 10}, "give x,"),
    ("pcb_import_placement", "placements", {"ref": "U1", "x": 10}, "ref"),
    ("pcb_move_components", "moves", {"designator": "U1", "rot": 90}, "mean rotation"),
    ("pcb_place_components", "placements", {**PART, "x_mils": 10}, "give x,"),
    ("pcb_place_components", "placements", {**PART, "libref": "R"}, "mean lib_reference"),
    ("pcb_place_pads", "pads", {"x": 0, "y": 0, "x_size": 20}, "x_size"),
]


@pytest.mark.parametrize("tool, name, item, said", CASES)
def test_the_call_is_refused_and_nothing_is_sent(call, tool, name, item, said):
    out, sent = call(tool, **{name: [item]})
    assert sent == []
    assert out["error"] == "UNREAD_KEYS" and said in out["reason"]
    assert f"{name}[0]" in out["reason"]


@pytest.mark.parametrize("tool, args, command", [
    ("lib_add_footprint_pads", {"pads": [
        {"designator": "1", "x": 1, "y": 2, "x_size": 3, "y_size": 4, "hole_size": 1,
         "hole_length": 2, "hole_rotation": 0, "plated": True, "shape": "roundrect",
         "corner_radius_length": 1, "rotation": 90, "layer": "TopLayer",
         "paste_expansion": -1, "mask_expansion": 1, "unnumbered": False}]},
     "library.add_footprint_pads"),
    ("lib_add_footprint_tracks", {"tracks": [
        {"x1": 0, "y1": 0, "x2": 1, "y2": 0, "width": 1, "layer": "TopOverlay"}]},
     "library.add_footprint_tracks"),
    ("pcb_import_placement", {"placements": [
        {"designator": "U1", "x": 1, "y": 2, "rotation": 0, "side": "top", "layer": ""}]},
     "pcb.import_placement"),
    ("pcb_move_components", {"moves": [{"designator": "U1", "x": 1, "y": 2, "rotation": 0}]},
     "pcb.batch_move_components"),
    ("pcb_place_components", {"placements": [
        {**PART, "x": 1, "y": 2, "designator": "R1", "lib_reference": "R", "comment": "1k",
         "rotation": 0, "layer": "TopLayer", "unique_id": "ABC", "pad_nets": {"1": "A"},
         "name_shown": True, "name_layer": "TopOverlay", "name_height": 40, "name_stroke": 6,
         "name_angle": 0, "name_mirror": False, "name_x": 1, "name_y": 2,
         "comment_shown": False}]}, "pcb.place_components"),
    ("pcb_place_pads", {"pads": [
        {"x": 1, "y": 2, "rotation": 0, "name": "1", "layer": "TopLayer", "net": "GND"}]},
     "pcb.place_pads"),
])
def test_every_documented_key_is_taken(call, tool, args, command):
    out, sent = call(tool, **args)
    assert [c for c, _ in sent] == [command], out


@pytest.mark.parametrize("tool, name, good, empty", [
    ("pcb_import_placement", "placements", {"designator": "U1", "x": 1}, {"x": 1}),
    ("pcb_move_components", "moves", {"designator": "U1", "x": 1}, {"designator": "U2"}),
    ("pcb_place_components", "placements", PART, {"footprint": "R"}),
])
def test_an_entry_left_out_is_named(call, tool, name, good, empty):
    out, _ = call(tool, **{name: [good, empty, good]})
    assert out["skipped"] == [1]
    out, _ = call(tool, **{name: [good]})
    assert "skipped" not in out


def test_an_item_that_is_no_object_is_refused():
    assert "pads[1] is not an object" in unread_keys([{"x": 1}, 3], {"x"}, "pads")
    assert unread_keys([], {"x"}, "pads") == unread_keys(None, {"x"}, "pads") == ""


@pytest.mark.parametrize("tool, name, item", [
    ("pcb_import_placement", "placements", {
        "designator": "U1", "footprint": "SOT23", "comment": "LDO", "x": 1, "y": 2,
        "rotation": 90, "layer": "TopLayer", "side": "top"}),
    ("lib_add_footprint_tracks", "tracks", {
        "layer": "TopOverlay", "layer_id": 33, "x1": 0, "y1": 0, "x2": 1, "y2": 0,
        "width": 5, "selected": False, "keepout": False}),
])
def test_what_the_matching_read_gives_goes_back_in(call, tool, name, item):
    """An export entry and a track as lib_get_footprint_primitives lists it."""
    out, sent = call(tool, **{name: [item]})
    assert len(sent) == 1, out


@pytest.mark.parametrize("more", [{}, {"shape": "custom", "outline": [[0, 0], [9, 0], [9, 9]]}])
def test_a_pad_may_be_named_with_name(call, more):
    out, sent = call("lib_add_footprint_pads", pads=[
        {"name": "7", "x": 0, "y": 0, "x_size": 5, "y_size": 5, **more}])
    assert len(sent) == 1 and "designator=7" in sent[0][1]["pads"].replace("==", "="), out


@pytest.mark.parametrize("tool, name, empty", [
    ("pcb_import_placement", "placements", {"x": 1}),
    ("pcb_move_components", "moves", {"designator": "U2"}),
    ("pcb_place_components", "placements", {"footprint": "R"}),
])
def test_when_every_entry_is_left_out_they_are_named_too(call, tool, name, empty):
    out, sent = call(tool, **{name: [empty, empty]})
    assert sent == [] and out["skipped"] == [0, 1]
