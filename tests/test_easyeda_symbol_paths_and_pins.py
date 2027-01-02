# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A symbol's outlines and vertical pins come across as EasyEDA draws them.

A part with a pin on top had that pin's body 300 mil too high, with the
wire end still right, so only the drawing showed it. Its two triangles,
drawn as paths, were missing with nothing said.
"""
from __future__ import annotations

import pytest

from eda_agent.libimport.easyeda import build_altium_plan, parse_component
from eda_agent.libimport.easyeda.kicad import symbol_to_kicad_sym
from eda_agent.libimport.easyeda.shapes import parse_subpaths


def _pin(number, x, y, angle, path):
    return (f"P~show~0~{number}~{x}~{y}~{angle}~gge{number}~0^^{x}~{y}^^{path}~#000"
            f"^^1~0~0~0~N{number}~end~~~#00F^^1~0~0~0~{number}~end~~~#00F")


def _component(*shapes):
    return parse_component({"result": {"dataStr": {
        "head": {"x": 400, "y": 300, "c_para": {"name": "PART"}},
        "shape": list(shapes)}}})


def _plan(*shapes):
    return build_altium_plan(_component(*shapes), "a.SchLib", "a.PcbLib")


def _pins(plan):
    return {p["designator"]: (p["x"], p["y"], p["rotation"], p["length"])
            for s in plan["steps"] if s["tool"] == "lib_add_pins"
            for p in s["args"]["pins"]}


def _lines(plan):
    return [(l["x1"], l["y1"], l["x2"], l["y2"])
            for s in plan["steps"] if s["tool"] == "lib_add_symbol_lines"
            for l in s["args"]["lines"]]


#: designator -> (wire end x, y, EasyEDA angle, drawn line), and where
#: Altium's pin sits: its body end, pointing out.
SIDES = {
    "right": ((420, 300, 0, "M 420 300 h -10"), (100, 0, 0, 100)),
    "top": ((400, 280, 90, "M 400 280 v 15"), (0, 50, 90, 150)),
    "left": ((380, 300, 180, "M380,300h10"), (-100, 0, 180, 100)),
    "bottom": ((400, 320, 270, "M 400 320 v -10"), (0, -100, 270, 100)),
}


@pytest.mark.parametrize("side", SIDES)
def test_a_pin_points_out_of_the_body_on_every_side(side):
    source, expected = SIDES[side]
    assert _pins(_plan(_pin(1, *source)))["1"] == expected


@pytest.mark.parametrize("path", [
    "M 400 280 V 295", "M 400 280 L 400 295", "M 400 280 l 0 15",
    "M 400 295 V 280", "M 400 295 L 400 280"])
def test_absolute_and_reversed_lines_read_the_same(path):
    assert _pins(_plan(_pin(1, 400, 280, 90, path)))["1"] == (0, 50, 90, 150)


@pytest.mark.parametrize("side", SIDES)
def test_a_pin_with_no_line_follows_its_angle(side):
    (x, y, angle, _), (_, _, outward, _) = SIDES[side]
    assert _pins(_plan(_pin(1, x, y, angle, "")))["1"][2:] == (outward, 300)


def test_kicad_gets_the_same_pin():
    text = symbol_to_kicad_sym(_component(_pin(1, 400, 280, 90, "M 400 280 v 15")))
    # KiCad's pin sits at the wire end and its angle runs into the body.
    assert "(at 0.0 5.08 270) (length 3.81)" in text


TRIANGLE = "PT~M 380 310 L 390 300 L 380 290 Z ~#880000~1~0~none~gge18~0~"


def test_a_closed_path_is_drawn_with_its_closing_edge():
    lines = _lines(_plan(TRIANGLE))
    corners = {(-200, -100), (-100, 0), (-200, 100)}
    assert len(lines) == 3
    assert {frozenset((l[:2], l[2:])) for l in lines} == {
        frozenset(corners - {c}) for c in corners}


def test_a_closing_point_written_out_adds_no_empty_edge():
    lines = _lines(_plan("PT~M 380 310 L 390 300 L 380 290 L 380 310 Z~#8~1~0~none~gge1~0"))
    assert len(lines) == 3 and all(l[:2] != l[2:] for l in lines)


def test_an_open_path_stays_open():
    assert len(_lines(_plan("PT~M 380 310 L 390 300 L 380 290~#8~1~0~none~gge1~0"))) == 2


def test_two_pieces_of_one_path_are_not_joined():
    lines = _lines(_plan("PT~M 380 310 L 390 300 M 400 300 L 410 300~#8~1~0~none~gge1~0"))
    assert lines == [(-200, -100, -100, 0), (0, 0, 100, 0)]


def test_a_filled_path_is_a_polygon():
    plan = _plan(TRIANGLE.replace("none", "#880000"))
    assert [s["tool"] for s in plan["steps"] if "symbol_" in s["tool"]] == [
        "lib_add_symbol_polygon"]


def test_relative_pieces_go_on_from_where_the_last_closed():
    assert parse_subpaths("M0 0 l10 0 l0 10 z m5 5 l1 0") == [
        ([(0, 0), (10, 0), (10, 10)], True), ([(5, 5), (6, 5)], False)]
    assert parse_subpaths("M0 0 L9 0 L9 9 Z L4 4") == [
        ([(0, 0), (9, 0), (9, 9)], True), ([(0, 0), (4, 4)], False)]


@pytest.mark.parametrize("shape", [
    "PT~M 380 310 C 381 311 382 312 390 300 Z~#8~1~0~none~gge77~0",
    "PT~M 380 310 L 385 305 q 1 2 3 4~#8~1~0~none~gge77~0",
    "A~not an arc~~#8~1~0~none~gge77~0",
    "ZZ~1~2~gge77~0"])
def test_a_shape_that_cannot_be_drawn_is_named(shape):
    plan = _plan(shape, TRIANGLE)
    assert len(_lines(plan)) == 3, "the rest of the symbol is still drawn"
    assert any("gge77" in w and "NOT drawn" in w for w in plan["warnings"])


def test_an_unfilled_outline_is_closed_and_empty_in_kicad():
    text = symbol_to_kicad_sym(_component(TRIANGLE))
    outline = text[text.index("(polyline"):]
    assert outline.count("(xy ") == 4 and "(fill (type none))" in outline
