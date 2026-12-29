# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A text already on a board is moved, never re-anchored.

Measured on AD 26.12: assigning XLocation and YLocation leaves the drawn
shape and the justification point where they were. The bounding box did not
follow, and a justified designator went back at its next turn.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from eda_agent.tools.rows import position_last, wire_rows
from tests.pascal_source import functions, strip_comments

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _body(unit, name):
    return functions(strip_comments((_SCRIPTS / unit).read_text(encoding="utf-8")))[name]


@pytest.mark.parametrize("unit,name", [
    ("RowsPcb.pas", "RowsPcbTextSet"), ("RowsPcbLibMore.pas", "RowsPcbLibTextSet"),
    ("PCB.pas", "PCB_CopyComponentPlacement"), ("PCB.pas", "PCB_Scale"),
    ("PCB.pas", "PCB_UpdateFootprintsFromLibrary")])
def test_no_existing_text_is_placed_by_its_anchor(unit, name):
    body = _body(unit, name)
    assert not re.search(r"\.[XY]Location\s*:=", body)
    assert "SetTextAnchor" in body


def test_the_anchor_is_brought_up_to_date_before_the_move():
    for name, delta in (("SetTextAnchor", "X - Txt.XLocation"),
                        ("SetTextAnchorX", "X - Txt.XLocation"),
                        ("SetTextAnchorY", "Y - Txt.YLocation")):
        body = _body("PCBGeneric.pas", name)
        assert body.index("MoveByXY(0, 0)") < body.index(delta)


def test_a_copied_text_is_placed_after_its_turn_and_size():
    body = _body("PCB.pas", "PCB_CopyComponentPlacement")
    for part in ("Name", "Comment"):
        place = body.index(f"SetTextAnchor(Dst.{part},")
        assert body.index(f"Dst.{part}.Rotation :=") < place
        assert body.index(f"Dst.{part}.Size :=") < place


def test_x_and_y_go_last_whatever_the_order_given():
    given = [{"id": "1", "y": 2, "x": 1, "rotation": 90, "?x": 5}, {"id": "2", "height": 40}]
    assert [list(r) for r in position_last(given)] == [
        ["id", "rotation", "?x", "x", "y"], ["id", "height"]]
    assert given[0]["x"] == 1 and list(given[0])[1] == "y"
    assert list(wire_rows(position_last(given))[0])[-2:] == ["x", "y"]


def test_only_a_texts_place_is_read_back_with_a_tolerance():
    body = _body("RowsPcb.pas", "RowsPcbWroteSame")
    assert "If (Kind = 'text') And ((Field = 'x') Or (Field = 'y')) Then" in body
    write = _body("RowsPcb.pas", "RowsPcbWrite")
    # A guard is still compared exactly.
    assert "RowsPcbFieldSame(Spec, Name, Have, Value)" in write
    assert "RowsPcbWroteSame(Kind, Spec, Key, Have, Value, Units)" in write
