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

from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Generic.pas"


def _body():
    return functions(strip_comments(_PAS.read_text(encoding="utf-8")))[
        "Gen_PlaceSchComponentsFromLibrary"]


def test_the_library_is_asked_once_a_part_is_loaded_and_before_it_is_put():
    body = _body()
    loaded = body.rindex("SchServer.LoadComponentFromLibrary(LibRef, LibPath)")
    asked = body.index("If (LibPath <> '') And DocIsModified(LibPath) Then")
    assert loaded < asked < body.index("PutLoadedComponent(SchDoc, Comp, X, Y, Rotation, Desig);")


def test_a_library_is_named_once_and_only_when_there_is_one():
    body = _body()
    assert "If Pos('\"' + EscapeJsonString(LibPath) + '\"', UnsavedLibs) = 0 Then" in body
    reply = body.index("If UnsavedLibs <> '' Then\n        ResponseBody := ResponseBody + ',\"libraries_unsaved\":['".replace("\n", "\r\n")
                       if "\r\n" in body else
                       "If UnsavedLibs <> '' Then\n        ResponseBody := ResponseBody + ',\"libraries_unsaved\":['")
    assert reply < body.index("Result := BuildSuccessResponse(RequestId, ResponseBody);")


def test_the_tool_says_what_the_key_means():
    from eda_agent.tools import generic
    text = Path(generic.__file__).read_text(encoding="utf-8")
    assert "``libraries_unsaved``" in text and "as last SAVED" in text
