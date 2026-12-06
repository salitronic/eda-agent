# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""pcb_set_grids reads and sets the default grid's own unit (#507).

The default grid ("Global Board Snap Grid") keeps its own unit, the one
the grid editor shows as Units and the file saves as DISPLAYUNIT.
snap_unit writes Board.SnapGridUnit, which left that unit as it was
(measured on AD 26.12, mm and mil alike). display_unit writes it on the
grid itself, inside the grid manager's bracket like the look, reads it
back, and the reply reports it with Altium's number. The grid numbers its
unit as the board's DisplayUnit does: 0 metric, 1 imperial.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eda_agent.tools import pcb
from tests.pascal_source import load

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


def _bodies() -> dict[str, str]:
    return load(_PCB, minimum=100)


def _helper(name: str) -> str:
    code = _PCB.read_text(encoding="utf-8", errors="replace")
    start = re.search(rf"(?m)^Function {name}\b", code)
    assert start, f"missing {name}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return code[start.start():start.start() + end.end()]


def test_the_unit_helpers_come_before_the_grid_code_that_uses_them():
    code = _PCB.read_text(encoding="utf-8", errors="replace")

    def at(name):
        return re.search(rf"(?m)^Function {name}\b", code).start()

    for helper in ("DisplayUnitName", "DisplayUnitWanted"):
        assert len(re.findall(rf"(?m)^Function {helper}\b", code)) == 1, helper
        for user in ("GridLookJson", "PCB_SetGrids", "PCB_BoardOptions"):
            assert at(helper) < at(user), (helper, user)


def test_the_unit_words_are_the_engines_numbers(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    lines = ["program gridunit;", "{$mode delphi}", "uses SysUtils;",
             _helper("DisplayUnitName"), _helper("DisplayUnitWanted"), "begin",
             "  WriteLn(DisplayUnitWanted('mil', 1));",
             "  WriteLn(DisplayUnitWanted(' MM ', 1));",
             "  WriteLn(DisplayUnitWanted('inch', 1));",
             "  WriteLn('[' + DisplayUnitName(0) + ']');",
             "  WriteLn('[' + DisplayUnitName(1) + ']');",
             "  WriteLn('[' + DisplayUnitName(-1) + ']');",
             "end."]
    path = tmp_path / "gridunit.pas"
    path.write_text("\n".join(lines), encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = tmp_path / ("gridunit.exe" if os.name == "nt" else "gridunit")
    got = subprocess.run([str(exe)], capture_output=True, text=True).stdout.splitlines()
    assert got == ["1", "0", "-1", "[mm]", "[mil]", "[]"]


def test_the_unit_is_checked_before_the_first_write():
    body = _bodies()["PCB_SetGrids"]
    begin = body.index("Mgr.BeginUpdate")
    for text in ("'display_unit is mm or mil'",
                 "no default grid, so its display unit cannot be set"):
        assert body.index(text) < begin, text
    assert body.index("GridUnit := DisplayUnitWanted(GridUnitStr, 1);") < begin
    # A board with no default grid refuses the unit rather than writing Nil.
    guard = body.index("If (G = Nil) And (GridUnit >= 0) Then")
    refusal = body.index("so its display unit cannot be set", guard)
    assert body.index("Exit;", refusal) < body.index("End;", refusal)


def test_the_unit_is_written_on_the_grid_inside_the_bracket_once():
    body = _bodies()["PCB_SetGrids"]
    begin = body.index("Mgr.BeginUpdate")
    end = body.index("Mgr.EndUpdate")
    write = "If GridUnit >= 0 Then Begin G.SetProperty_DisplayUnit(GridUnit); Changed := True; End;"
    assert body.count("SetProperty_DisplayUnit") == 1
    assert begin < body.index(write) < end
    # snap_unit stays the board's: it does not write the grid's unit.
    assert "Board.SnapGridUnit := UnitWanted" in body
    assert "Board.DisplayUnit" not in body


def test_the_unit_is_read_back_after_the_bracket():
    body = _bodies()["PCB_SetGrids"]
    end = body.index("Mgr.EndUpdate")
    read = body.index("Try N := G.GetProperty_DisplayUnit; Except End;")
    assert read > end
    assert body.index("If N <> GridUnit Then", read) > read
    assert body.index("""'"display_unit"'""", read) > read


def test_the_reply_reports_the_unit_with_altiums_number():
    look = _bodies()["GridLookJson"]
    assert "Try GridUnit := G.GetProperty_DisplayUnit; Except End;" in look
    assert "JsonStr('display_unit', DisplayUnitName(GridUnit))" in look
    assert "JsonInt('display_unit_raw', GridUnit)" in look


def _tool(monkeypatch):
    sent = []

    class _Bridge:
        async def send_command_async(self, command, params, **kwargs):
            sent.append((command, params))
            return {"success": True}

    monkeypatch.setattr(pcb, "get_bridge", lambda: _Bridge())
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    pcb.register_pcb_tools(_Mcp())
    return captured["pcb_set_grids"], sent


def test_the_tool_sends_the_unit(monkeypatch):
    tool, sent = _tool(monkeypatch)
    asyncio.run(tool(display_unit=" MM"))
    assert sent == [("pcb.set_grids", {"display_unit": "mm"})]


@pytest.mark.parametrize("bad", ["inch", "", "mils", "metric"])
def test_the_tool_refuses_another_unit_before_sending(monkeypatch, bad):
    tool, sent = _tool(monkeypatch)
    result = asyncio.run(tool(display_unit=bad))
    assert sent == [] and result["ok"] is False
    assert result["reason"] == "display_unit is mm or mil"
