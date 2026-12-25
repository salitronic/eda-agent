# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""No symbol tool gives two symbols of one library the same name.

Altium takes the second one in silence and renames it to NAME_1 on save,
case ignored. Every handler that names a symbol asks first.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.pascal_source import load

_LIBRARY = (Path(__file__).resolve().parents[1]
            / "scripts" / "altium" / "Library.pas")


@pytest.fixture(scope="module")
def lib():
    return load(_LIBRARY, minimum=40)


@pytest.mark.parametrize("handler, mine", [
    ("Lib_CreateSymbol", "Nil"),
    ("Lib_RenameComponent", "Component"),
    ("Lib_BatchRename", "Component"),
])
def test_the_name_is_checked_before_the_symbol_is_added(lib, handler, mine):
    body = lib[handler]
    name = "Name" if mine == "Nil" else "NewName"
    check = body.index(f"LibNameTaken(SchLib, {name}, {mine})")
    assert check < body.index("SchLib.AddSchComponent(Component);")


def test_a_symbol_does_not_hold_its_own_name_against_itself(lib):
    # A change of case finds the symbol itself, through another reference.
    body = lib["LibNameTaken"]
    assert "Holder.I_ObjectAddress <> Mine.I_ObjectAddress" in body


def test_a_line_waits_for_a_name_another_line_gives_up(lib):
    body = lib["Lib_BatchRename"]
    taken = body.index("LibNameTaken(")
    assert body.index("Inc(I);", taken) < body.index("RemoveSchComponent(", taken)
    # A pass that renames nothing ends the loop.
    loop = body.index("While Progress And (Waiting.Count > 0) Do")
    assert loop < body.index("Progress := False;") < taken
    assert body.index("Inc(Renamed);") < body.rindex("Progress := True;")


def test_what_still_waits_is_reported(lib):
    body = lib["Lib_BatchRename"]
    left = body.index("For I := 0 To Waiting.Count - 1 Do")
    assert body.index("Inc(Failed);", left) < body.index(
        "another symbol is already named", left)
