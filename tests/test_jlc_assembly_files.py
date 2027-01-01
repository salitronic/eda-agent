# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""JLCPCB's BOM and CPL are written from the board, not by hand.

A take read proj_get_bom and pcb_export_coordinates and wrote both CSVs
with Write, the rotation and origin conventions unchecked.
"""

from __future__ import annotations

import asyncio
import csv

from eda_agent.tools import project


class _B:
    def __init__(self, boards=(r"C:\work\RoundLED.PcbDoc",)):
        self.boards = boards
        self.focused = ""

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "application.get_open_documents":
            return {"documents": [{"file_path": b} for b in self.boards]}
        if command == "pcb.focus_board":
            self.focused = params["board_path"]
            return {"success": True}
        if command == "pcb.export_coordinates":
            assert self.focused, "the board is brought forward before it is read"
            return {"board_name": "RoundLED.PcbDoc", "placements": [
                {"designator": "C1", "footprint": "C0402", "comment": "100nF",
                 "x": 5100, "y": 5000, "rotation": 90.0, "side": "Bottom"},
                {"designator": "C2", "footprint": "C0402", "comment": "100nF",
                 "x": 5200, "y": 5000, "rotation": 450.0, "side": "Top"},
                {"designator": "U1", "footprint": "SOT23-5", "comment": "LDO",
                 "x": 5000, "y": 5100, "rotation": 0.0, "side": "Top"}]}
        if command == "project.get_board_info":
            return {"origin_x": 5000, "origin_y": 5000}
        if command == "project.get_component_info_batch":
            return {"components": [
                {"designator": "C1", "parameters": {"LCSC": "C307331"}},
                {"designator": "C2", "parameters": {"lcsc": "C307331"}},
                {"designator": "U1", "parameters": {"LCSC": "*"}}]}
        raise AssertionError(command)


def test_both_files_come_from_the_board(tmp_path, monkeypatch):
    monkeypatch.setattr(project, "get_bridge", lambda: _B())
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    project.register_project_tools(_Mcp())
    refused = asyncio.run(tools["proj_export_jlc_assembly"](str(tmp_path)))
    assert not refused["ok"] and refused["check"] == "fab_export"
    assert refused["without_lcsc"] == ["U1"] and not list(tmp_path.glob("*.csv"))
    out = asyncio.run(tools["proj_export_jlc_assembly"](str(tmp_path), not_placed=["u1"]))
    assert out["without_lcsc"] == ["U1"] and out["bom_rows"] == 1
    assert "note" not in out   # nothing is left for JLC to skip
    assert out["not_placed"] == ["U1"]
    bom = list(csv.reader(open(out["bom_path"], encoding="utf-8")))
    assert bom[0] == ["Comment", "Designator", "Footprint", "LCSC Part #"]
    assert ["100nF", "C1,C2", "C0402", "C307331"] in bom
    cpl = list(csv.reader(open(out["cpl_path"], encoding="utf-8")))
    assert cpl[0] == ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
    assert cpl[1] == ["C1", "2.5400mm", "0.0000mm", "Bottom", "90"]
    assert cpl[2][4] == "90", "rotation kept within a turn"
    assert out["cpl_path"].endswith("RoundLED_CPL_JLCPCB.csv")


def _tool(monkeypatch, bridge):
    monkeypatch.setattr(project, "get_bridge", lambda: bridge)
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    project.register_project_tools(_Mcp())
    return tools["proj_export_jlc_assembly"]


def test_with_two_boards_open_the_export_names_its_board(tmp_path, monkeypatch):
    two = _B(boards=(r"C:\a\One.PcbDoc", r"C:\b\Two.PcbDoc"))
    run = _tool(monkeypatch, two)
    refused = asyncio.run(run(str(tmp_path), not_placed=["U1"]))
    assert not refused["ok"] and "several boards are open" in refused["reason"]
    assert not list(tmp_path.glob("*.csv"))
    out = asyncio.run(run(str(tmp_path), not_placed=["U1"], board_path=r"C:\b\Two.PcbDoc"))
    assert out["ok"] and out["board"] == r"C:\b\Two.PcbDoc" and two.focused == out["board"]


def test_a_part_left_off_is_in_neither_file(tmp_path, monkeypatch):
    """C2 has an LCSC number, so JLC would fit it if either file named it."""
    run = _tool(monkeypatch, _B())
    out = asyncio.run(run(str(tmp_path), not_placed=["c2", "U1"]))
    assert out["ok"] and out["not_placed"] == ["C2", "U1"] and out["parts"] == 1
    for path, wanted in ((out["bom_path"], ["100nF", "C1", "C0402", "C307331"]),
                         (out["cpl_path"], ["C1", "2.5400mm", "0.0000mm", "Bottom", "90"])):
        rows = list(csv.reader(open(path, encoding="utf-8")))
        assert rows[1:] == [wanted]


def test_a_name_that_is_not_on_the_board_refuses(tmp_path, monkeypatch):
    run = _tool(monkeypatch, _B())
    out = asyncio.run(run(str(tmp_path), not_placed=["C22", "U1"]))
    assert not out["ok"] and out["not_on_the_board"] == ["C22"]
    out = asyncio.run(run(str(tmp_path), not_placed=["C1", "C2", "U1"]))
    assert not out["ok"] and "every part" in out["reason"]
    assert not list(tmp_path.glob("*.csv"))
