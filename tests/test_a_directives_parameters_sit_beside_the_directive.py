# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A directive's parameter texts are placed beside the directive.

sch_place_blanket with a visible ClassName printed the class name at the
sheet origin, outside the frame and over another text: a new parameter
sits at (0, 0) and nothing moved it (AD 23.3.1, script 2026.12.02.1;
obj_query gave Location 0, 0 for every parameter of the directive).

Both routines that build a directive's parameters now place each one.
At the directive's own location a shown text prints on top of the
directive's symbol (seen in a print). Right of the symbol by 250 mil it
reads clear, and 50 mil up keeps it off the blanket edge or wire the
directive stands on; every further shown one goes a row (100 mil) above
the last. Seen in a print on AD 23.3.1 with two shown parameters at
+250 mil, on the edge and a row above it.
"""
from __future__ import annotations

from pathlib import Path

from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Generic.pas"


def _fns():
    return functions(strip_comments(_PAS.read_text(encoding="utf-8")))


def test_a_name_value_list_places_each_parameter_beside_the_directive():
    body = _fns()["NewParamSet"]
    text = body.index("Param.Text := PValue;")
    placed = body.index(
        "Param.Location := Point(MilsToCoordF(X + 250), MilsToCoordF(Y + 50 + 100 * Added));", text)
    added = body.index("PSet.AddSchObject(Param);", placed)
    counted = body.index("Inc(Added);", added)
    assert text < placed < added < counted


def test_indexed_parameters_step_up_by_the_shown_ones_only():
    body = _fns()["NewParamSetFrom"]
    assert body.index("Shown := 0;") < body.index("For I := 0 To N - 1 Do")
    text = body.index("Param.Text := PValue;")
    placed = body.index(
        "Param.Location := Point(MilsToCoordF(X + 250), MilsToCoordF(Y + 50 + 100 * Shown));", text)
    hidden = body.index("Param.IsHidden := True;", placed)
    shown = body.index("Shown := Shown + 1;", hidden)
    added = body.index("PSet.AddSchObject(Param);", shown)
    assert text < placed < hidden < shown < added


def test_the_location_is_written_whole():
    """A record property is returned by value: a write to Location.X
    compiles, reports success and changes nothing."""
    for name in ("NewParamSet", "NewParamSetFrom"):
        body = _fns()[name]
        assert "Param.Location.X :=" not in body and "Param.Location.Y :=" not in body
