# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A library symbol that is removed is no longer the remembered one.

The symbol made last in a session is found by name through the reference
the script kept when it made it (LastCreatedLibComponent), because the
library's own index and walk cannot see it yet. Nothing dropped that
reference when the symbol was deleted. MEASURED on AD 23.3.1, script
2026.12.09.2: lib_create_symbol GONE_B, lib_delete_component GONE_B,
then lib_get_component_details GONE_B answered the whole symbol while
lib_get_components no longer listed it. A symbol deleted that was not
the last one made answered COMPONENT_NOT_FOUND. GetTargetLibComponent
hands the same reference to the drawing commands.

Every place that removes a symbol for good now forgets it first, while
it is still a component of its library. A rename removes and adds the
same component and remembers it again, so it does not forget.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.pascal_source import load

_ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _main():
    return load(_ALTIUM / "Main.pas", minimum=50)


def _lib():
    return load(_ALTIUM / "Library.pas", minimum=40)


def test_forgetting_clears_all_three_only_for_the_same_symbol():
    body = _main()["ForgetLibComponent"]
    same = body.index("Comp.I_ObjectAddress = LastCreatedLibComponent.I_ObjectAddress")
    leave = body.index("If Not Same Then Exit;")
    assert same < leave < body.index("LastCreatedLibComponent := Nil;")
    assert "LastCreatedLibComponentName := '';" in body
    assert "LastCreatedLibDocAddr := 0;" in body


def test_the_remembered_symbol_is_read_only_for_its_own_library():
    # A read off a symbol of a closed library raises an error box no Try
    # catches, so the document is checked before any address is compared.
    body = _main()["ForgetLibComponent"]
    assert body.index("If RememberedLibComponent(Doc) = Nil Then Exit;") < body.index(
        "LastCreatedLibComponent.I_ObjectAddress")


def _removals(body: str) -> list[tuple[str, str]]:
    """(library, component) of every RemoveSchComponent in ``body``."""
    return re.findall(r"(\w+)\.RemoveSchComponent\((\w+)\)", body)


def test_a_delete_forgets_before_it_removes():
    body = _lib()["Lib_DeleteComponent"]
    assert body.index("ForgetLibComponent(SchLib, Component);") < body.index(
        "SchLib.RemoveSchComponent(Component);")


def test_every_removal_for_good_forgets_first():
    lib = _lib()
    # The same component is added back under its new name and remembered
    # again; the holder is an empty symbol the script made and never
    # remembered.
    kept = {"Lib_RenameComponent", "Lib_BatchRename"}
    seen = 0
    for name, body in lib.items():
        for library, comp in _removals(body):
            if name in kept or comp == "Holder":
                continue
            seen += 1
            forget = f"ForgetLibComponent({library}, {comp});"
            assert forget in body, (name, library, comp)
            assert body.index(forget) < body.index(
                f"{library}.RemoveSchComponent({comp})"), (name, comp)
    assert seen >= 4


def test_a_rename_still_removes_adds_and_remembers():
    body = _lib()["Lib_RenameComponent"]
    assert "ForgetLibComponent(" not in body
    assert "RememberLibComponent(SchLib, Component, NewName);" in body
