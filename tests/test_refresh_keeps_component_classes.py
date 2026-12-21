# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A part refreshed from its library stays in its component classes.

Measured on AD 26.12: a part taken off the board leaves its classes when
the edit that removed it closes. A new part added back within that edit
reads as a member until then, and is dropped with the old one.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import pcb as pcb_tools
from eda_agent.tools.bulk import SEQUENTIAL_TOOLS
from tests.pascal_source import load

_ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _refresh(monkeypatch, tmp_path, not_restored):
    lib = tmp_path / "Parts.PcbLib"
    lib.write_text("library")

    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            if command == "library.get_footprints":
                return {"footprints": [{"name": "C0402"}]}
            if command == "pcb.focus_board":
                return {"focused": True}
            reply = {"board": "B.PcbDoc", "updated": 1, "failed": 0, "items": [
                {"designator": d, "ok": True, "pattern": "C0402",
                 "library": str(lib)} for d in params["designators"].split("|")]}
            if params["dry_run"] == "false" and not_restored is not None:
                reply["component_classes_not_restored"] = not_restored
            return reply

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: _Bridge())
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def reg(fn):
                tools[fn.__name__] = fn
                return fn
            return reg

        def __getattr__(self, n):
            return lambda *a, **k: (lambda fn: fn)

    pcb_tools.register_pcb_tools(_Mcp())
    return asyncio.run(tools["pcb_update_footprints_from_library"](
        designators=["C1"], library_path=str(lib)))


def test_a_class_a_part_did_not_go_back_into_is_named(monkeypatch, tmp_path):
    result = _refresh(monkeypatch, tmp_path, ["C1: Power"])
    assert result["updated"] == 1
    assert result["component_classes_not_restored"] == ["C1: Power"]


def test_an_older_script_without_the_list_still_answers(monkeypatch, tmp_path):
    assert _refresh(monkeypatch, tmp_path, None)["component_classes_not_restored"] == []


def test_the_classes_go_back_after_the_removing_edit_has_closed():
    body = load(_ALTIUM / "PCB.pas")["PCB_UpdateFootprintsFromLibrary"]
    read = body.index("OldClasses := ComponentClassNames(Board, OldC);")
    removed = body.index("Board.RemovePCBObject(OldC);")
    closed = body.rindex("PcbEndEdit(0);")
    restored = body.index("RestoreComponentClasses(Board, SavedClasses)")
    assert read < removed < closed < restored


def test_a_list_of_refreshes_shares_no_edit():
    """Its one edit would still be open when the classes go back."""
    assert "pcb_update_footprints_from_library" in SEQUENTIAL_TOOLS


def test_only_user_classes_go_back_and_are_read_once_the_edit_closed():
    funcs = load(_ALTIUM / "PCB.pas")
    assert "Not Cls.SuperClass" in funcs["ComponentClassNames"]
    restore = funcs["RestoreComponentClasses"]
    assert "Cls.AddMemberByName(Des)" in restore
    assert "If Pass = 1 Then PcbEndEdit(0);" in restore
    assert "If Pass = 2 Then" in restore
