# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Comparing two boards or two sheets, and drawing a library symbol."""
from __future__ import annotations

from eda_agent.design.doc_diff import compare_boards, compare_sheets, tally_added
from eda_agent.render.symbol_svg import count_primitives, render_symbol_svg


def _board():
    return {
        "part": [{"designator": "R1", "pattern": "0603", "layer": "Top", "x": 100,
                  "y": 200, "rotation": 0}],
        "pad": [{"designator": "R1", "name": "1", "x": 70, "y": 200, "x_size": 30,
                 "y_size": 30, "net": "A"},
                {"designator": "", "name": "", "x": 0, "y": 0, "x_size": 60,
                 "y_size": 60, "hole": 30, "net": ""}],
        "track": [{"layer": "Top", "x1": 0, "y1": 0, "x2": 100, "y2": 0,
                   "width": 10, "net": "A"}],
    }


def test_the_same_board_is_identical():
    out = compare_boards(_board(), _board())
    assert out["identical"] and out["differences"] == 0


def test_a_moved_part_is_named_with_its_change():
    b = _board()
    b["part"][0]["x"] = 150
    part = compare_boards(_board(), b)["kinds"]["part"]
    assert part["changed"] == 1
    assert part["examples_changed"][0] == {"name": "R1", "changed": {"x": [100, 150]}}


def test_a_moved_track_reads_as_one_removed_and_one_added():
    b = _board()
    b["track"][0]["y2"] = 50
    track = compare_boards(_board(), b)["kinds"]["track"]
    assert (track["only_in_a"], track["only_in_b"]) == (1, 1)


def test_tolerance_hides_a_small_shift():
    b = _board()
    b["part"][0]["x"] = 100.4
    b["track"][0]["x2"] = 100.3
    assert compare_boards(_board(), b, tolerance=1.0)["identical"]
    assert not compare_boards(_board(), b)["identical"]


def test_a_moved_parts_own_primitives_are_left_to_the_part():
    a, b = _board(), _board()
    a["track"].append({"owner": "component", "layer": "TopOverlay", "x1": 90, "y1": 0,
                       "x2": 110, "y2": 0, "width": 6})
    b["track"].append({"owner": "component", "layer": "TopOverlay", "x1": 140, "y1": 0,
                       "x2": 160, "y2": 0, "width": 6})
    b["part"][0]["x"] = 150
    assert compare_boards(a, b)["differences"] == 1
    assert compare_boards(a, b, footprint_primitives=True)["differences"] == 3


def test_a_free_pad_is_compared_by_geometry():
    b = _board()
    b["pad"][1]["hole"] = 40
    pad = compare_boards(_board(), b)["kinds"]["pad"]
    assert pad["free_pads"]["only_in_a"] == 1 and pad["only_in_b"] == 1


def _sheet():
    return {"components": [{"des": "U1", "lib_ref": "LM358", "x": 1000, "y": 1000,
                            "rot": 0, "params": [{"name": "Value", "text": "x"}]}],
            "wires": [{"verts": [{"x": 0, "y": 0}, {"x": 100, "y": 0}]}],
            "net_labels": [{"text": "VIN", "x": 50, "y": 0}]}


def test_sheets_compare_parts_by_designator_and_wires_by_place():
    b = _sheet()
    b["components"][0]["lib_ref"] = "LM324"
    b["wires"].append({"verts": [{"x": 0, "y": 100}, {"x": 100, "y": 100}]})
    out = compare_sheets(_sheet(), b)
    assert out["kinds"]["component"]["examples_changed"][0]["changed"] == {
        "lib_ref": ["LM358", "LM324"]}
    assert out["kinds"]["wire"]["only_in_b"] == 1
    assert out["kinds"]["net_label"]["only_in_a"] == 0
    assert out["differences"] == 2


def test_parts_sharing_a_designator_are_each_counted():
    a = _sheet()
    a["components"].append(dict(a["components"][0], x=3000))
    out = compare_sheets(a, {"components": []})["kinds"]["component"]
    assert out["only_in_a"] == 2 and out["names_only_in_a"] == ["U1", "U1#2"]


def test_tally_added_keeps_only_gains():
    assert tally_added({"track@Mechanical 1": 2}, {"track@Mechanical 1": 6,
                                                  "arc@Mechanical 1": 1,
                                                  "pad@Top Layer": 0}) == {
        "arc@Mechanical 1": 1, "track@Mechanical 1": 4}


def test_a_symbol_draws_its_body_and_pins():
    prims = {"rectangle": [{"x1": 0, "y1": 0, "x2": 400, "y2": 300, "solid": True}],
             "pin": [{"designator": "1", "name": "IN", "x": -200, "y": 100,
                      "length": 200, "orientation": 180},
                     {"designator": "2", "name": "NC", "x": 600, "y": 100,
                      "length": 200, "orientation": 0, "hidden": True}]}
    svg = render_symbol_svg(prims, title="AMP")
    assert svg.startswith("<svg") and "<rect" in svg
    assert 'data-pin="1"' in svg and 'data-pin="2"' not in svg
    assert count_primitives(prims) == {"pin": 2, "rectangle": 1}


def test_a_pin_runs_from_its_electrical_end_back_to_the_body():
    from eda_agent.render.symbol_svg import _pin_ends
    assert _pin_ends({"x": -500, "y": 300, "length": 200, "orientation": 180})[:4] == (
        -500, 300, -300, 300)
    assert _pin_ends({"x": 0, "y": 500, "length": 200, "orientation": 1})[:4] == (
        0, 500, 0, 300)
