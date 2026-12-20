# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A command given library_path works on that library or refuses.

Altium hands out the current library only. Opening a path that does not
exist makes a new, empty library of that name, and an open that leaves
another document in front leaves another library current: either way the
answer carried the path asked for and the contents of something else.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from eda_agent.bridge.exceptions import raise_for_code
from eda_agent.tools import library
from tests.pascal_source import functions, strip_comments

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _code(unit: str) -> str:
    return strip_comments((_SCRIPTS / unit).read_text(encoding="utf-8", errors="replace"))


_LIB = functions(_code("Library.pas"))

#: How a routine that opens a library makes sure of the one it got.
_OWN_CHECK = ("SchLibIsAtPath(", "PcbLibPathProblem(", "WRONG_DOCUMENT_FOCUSED")


def test_every_command_that_opens_a_library_is_gated_or_checks_itself():
    routes = dict(re.findall(r"'(\w+)':\s*Result := (Lib_\w+)\(Params",
                             _LIB["HandleLibraryCommand"]))
    gated = set(re.findall(r"Action = '(\w+)'", _LIB["LibActionOpensNamedLibrary"]))
    opening = {a for a, f in routes.items()
               if "'library_path'" in _LIB[f] and "WorkspaceManager:OpenObject" in _LIB[f]
               and ("GetCurrentPCBLibrary" in _LIB[f] or "GetCurrentSchDocument" in _LIB[f])}
    assert len(opening) > 20
    unchecked = {a for a in opening - gated
                 if not any(c in _LIB[routes[a]] for c in _OWN_CHECK)}
    # reload_library closes the library and opens it again from its file.
    assert unchecked <= {"reload_library"}
    assert gated <= set(routes)


def test_the_gate_runs_before_any_command_and_puts_the_focus_back():
    body = _LIB["HandleLibraryCommand"]
    gate = body.index("NamedLibraryProblem(Action")
    assert body.index("SavedFocus := CurrentFocusedDocPath(0)") < gate < body.index("Case Action Of")
    assert "RestoreFocusedDoc(SavedFocus)" in body[gate:body.index("Case Action Of")]


def test_a_missing_path_is_refused_before_anything_opens_it():
    gate = _LIB["NamedLibraryProblem"]
    assert gate.index("MissingLibraryProblem(") < gate.index("BringLibraryForward(")
    rows = functions(_code("RowsCore.pas"))["RowsOpenPcbLib"]
    assert rows.index("MissingLibraryProblem(") < rows.index("BringLibraryForward(")
    assert "OpenObject" not in rows


class _Bridge:
    def __init__(self, code):
        self.code = code

    async def send_command_async(self, command, params=None, **_):
        if command == "application.get_open_documents":
            return [{"file_path": r"C:\l\A.PcbLib"}]
        raise_for_code(self.code, "the active document is S.SchDoc")


def test_a_library_that_was_not_read_is_named():
    pads, why = asyncio.run(library._footprint_pads(_Bridge("WRONG_LIBRARY"), "FP"))
    assert pads is None
    assert r"C:\l\A.PcbLib" in why and "S.SchDoc" in why


def test_a_library_read_without_the_footprint_is_not_reported_as_unread():
    assert asyncio.run(library._footprint_pads(_Bridge("NO_FOOTPRINT"), "FP")) == (None, "")
