# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A placement on a sheet is refused when a schematic library is in front.

SchServer.GetCurrentSchDocument answers with a library as readily as with a
sheet, and the placement routines only asked whether it was Nil. SEEN on
AD 23.3.1, script 2026.12.12.1: a pin read brought a library forward, and the
next sch_place_wires and sch_place_port answered success and drew into the
library symbol that was current. The library was saved with them.

The check stands once, ahead of the dispatch, so a placement added later is
covered by its name.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.pascal_source import load

_ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


# Placed on a harness wiring diagram, which is not a sheet either.
_HARNESS = {"place_harness_connectors", "place_harness_wires"}


def _units():
    return load(_ALTIUM / "Generic.pas", minimum=40)


def _actions() -> dict[str, str]:
    body = _units()["HandleGenericCommand"]
    return dict(re.findall(r"'(\w+)'\s*:\s*Result := (\w+)\(", body))


def test_the_check_runs_before_any_routine():
    body = _units()["HandleGenericCommand"]
    check = body.index("Result := PlacementRefusal(Action, Params, RequestId);")
    assert check < body.index("If Result <> '' Then Exit;") < body.index("Case Action Of")


def test_a_library_is_refused_and_the_error_says_what_to_do():
    body = _units()["PlacementRefusal"]
    assert "If Kind <> eSchLib Then Exit;" in body
    assert "'WRONG_DOC_KIND'" in body
    assert "Nothing was placed" in body and "app_set_active_document" in body


def test_a_missing_document_is_left_to_the_routine():
    body = _units()["PlacementRefusal"]
    assert body.index("If SchDoc = Nil Then Exit;") < body.index("SchDoc.ObjectId")


def test_every_action_that_places_by_current_document_is_covered():
    units = _units()
    covered = 0
    for action, routine in _actions().items():
        if not routine.startswith(("Gen_Place", "Gen_StubPins")):
            continue
        assert action.startswith("place_") or action == "stub_pins", action
        covered += "GetCurrentSchDocument" in units[routine]
    assert covered >= 25
    assert "Copy(Action, 1, 6) <> 'place_'" in units["PlacementRefusal"]
    assert "Action <> 'stub_pins'" in units["PlacementRefusal"]


def test_a_sheet_named_by_path_is_the_one_checked():
    """A routine that takes sheet_path may place while a library is in
    front; one that does not must not be excused by a stray sheet_path."""
    units = _units()
    named = set(re.findall(r"Action = '(\w+)'", units["PlacementRefusal"])) - _HARNESS
    takes = {a for a, r in _actions().items()
             if a.startswith("place_") and "'sheet_path'" in units[r]}
    assert named == takes


def test_harness_placements_are_left_to_their_own_document_check():
    units = _units()
    body = units["PlacementRefusal"]
    skip = body.index("(Action = 'place_harness_connectors') Or (Action = 'place_harness_wires')")
    assert skip < body.index("GetCurrentSchDocument")
    routines = _actions()
    for action in _HARNESS:
        routine = units[routines[action]]
        assert "HarnessDiagramFor(" in routine and "'NOT_A_WIRING_DIAGRAM'" in routine
