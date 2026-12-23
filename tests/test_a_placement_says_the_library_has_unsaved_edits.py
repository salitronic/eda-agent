# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A placement from a library with unsaved edits says so.

On AD 23.3.1 a symbol given two pins through lib_add_pins and placed with
sch_place_components before the library was saved arrived on the sheet
with no pins: the part is the symbol as last saved. The call answered
placed 1 and nothing more. After a save the same call placed the pins.
The bulk placement now names such a library in ``libraries_unsaved``;
nothing is refused.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Generic.pas"


@pytest.fixture(scope="module")
def fns():
    return functions(strip_comments(_PAS.read_text(encoding="utf-8")))


def test_the_library_is_asked_once_a_part_is_loaded_and_before_it_is_put(fns):
    body = fns["Gen_PlaceSchComponentsFromLibrary"]
    loaded = body.rindex("SchServer.LoadComponentFromLibrary(LibRef, LibPath)")
    asked = body.index("AddUnsavedLib(LibPath, UnsavedLibs);")
    assert loaded < asked < body.index("PutLoadedComponent(SchDoc, Comp, X, Y, Rotation, Desig);")


def test_a_library_is_named_once_and_only_when_it_has_edits(fns):
    body = fns["AddUnsavedLib"]
    assert "If Not DocIsModified(LibPath) Then" in body
    # Altium's flag misses edits made through the API: the bridge's record is asked too.
    assert "EdBodyOf(EdRecord, EdKeyFor(LibPath))" in body
    assert "If EdPart(Body, Chr(2), 6) <> 'E' Then Exit;" in body
    assert "If Pos(Quoted, Libs) > 0 Then Exit;" in body
    assert "If Libs <> '' Then Result := ',\"libraries_unsaved\":['" in fns["UnsavedLibsField"]


@pytest.mark.parametrize("name", [
    "Gen_PlaceSchComponentsFromLibrary", "Gen_PlaceSchComponentFromLibrary",
    "Gen_PlaceHarnessConnectors", "SwapLoadedSymbol"])
def test_every_way_a_library_symbol_reaches_a_sheet_says_it(fns, name):
    body = fns[name]
    start = body.index("UnsavedLibs := '';")
    asked = body.index("AddUnsavedLib(LibPath, UnsavedLibs);")
    assert start < asked < body.index("UnsavedLibsField(UnsavedLibs)")


def test_every_loader_of_a_library_symbol_is_covered(fns):
    load = "SchServer.LoadComponentFromLibrary("
    assert {n for n, b in fns.items() if load in b} == {
        "Gen_PlaceSchComponentsFromLibrary", "Gen_PlaceSchComponentFromLibrary",
        "Gen_PlaceHarnessConnectors", "SwapSchSymbol"}
    assert "Result := SwapLoadedSymbol(" in fns["SwapSchSymbol"]


def test_the_tool_says_what_the_key_means():
    from eda_agent.tools import generic
    text = Path(generic.__file__).read_text(encoding="utf-8")
    assert "``libraries_unsaved``" in text and "as last SAVED" in text
