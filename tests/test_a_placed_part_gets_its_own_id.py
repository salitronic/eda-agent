# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A part loaded from a library gets a new UniqueId before it joins a sheet.

A loaded symbol carries the UniqueId stored in its library. Kept, the same
part has one id on every sheet of a project, and Altium matches parts to
the board by that id.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.pascal_source import functions, strip_comments

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _fns(unit):
    return functions(strip_comments((_SCRIPTS / unit).read_text(encoding="utf-8")))


def _sheet_adds():
    for unit in ("Generic.pas", "Library.pas"):
        for name, body in _fns(unit).items():
            for var in ("Comp", "NewComp"):
                if f"SchDoc.AddSchObject({var});" in body:
                    yield unit, name, var, body


def test_every_placement_route_is_covered():
    found = {name for _, name, _, _ in _sheet_adds()}
    assert {"Gen_PlaceSchComponentFromLibrary", "PutLoadedComponent",
            "SwapLoadedSymbol", "DbLibPlaceOne"} <= found


@pytest.mark.parametrize("unit,name,var,body", list(_sheet_adds()),
                         ids=lambda v: v if isinstance(v, str) and len(v) < 60 else "")
def test_the_new_id_comes_before_the_add(unit, name, var, body):
    add = body.index(f"SchDoc.AddSchObject({var});")
    assert f"SchGiveNewUniqueId({var});" in body[:add], f"{unit}: {name}"


def test_a_swap_gives_the_old_id_back_after_the_old_part_is_gone():
    body = _fns("Generic.pas")["SwapLoadedSymbol"]
    gone = body.index("SchDoc.RemoveSchObject(OldComp)")
    assert body.index("SchGiveNewUniqueId(NewComp);") < gone
    assert gone < body.index("NewComp.SetState_UniqueId(OldId)")


def test_an_id_that_does_not_take_is_reported():
    body = _fns("Main.pas")["SchGiveNewUniqueId"]
    assert "DM_GenerateUniqueID" in body
    assert body.index("IdBack := Comp.UniqueId") < body.index("NoteWriteFailed(")
