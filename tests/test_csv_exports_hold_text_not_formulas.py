# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Names from a design reach a spreadsheet as text, in every CSV we write."""

from __future__ import annotations

import asyncio
import csv
import io

import pytest

from eda_agent.export.csv_text import csv_row, original_text, text_cell
from eda_agent.export.stackup_csv import format_stackup_csv
from eda_agent.export.variant_matrix_csv import format_variant_matrix_csv
from eda_agent.tools import kicad_board, project
from eda_agent.tools.pcb import parse_tabular_netlist

BAD = '=HYPERLINK("http://example.test","x")'


def _cells(text):
    return [cell for row in csv.reader(io.StringIO(text)) for cell in row]


def _tools(register):
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    register(_Mcp())
    return tools


@pytest.mark.parametrize("value", [
    BAD, "=1+1", "@SUM(A1)", "+cmd|' /C calc'!A0", "-HYPERLINK(1)", "+A1*(2)",
    "\t=1+1", "\r=1+1", "\n@x", " =1+1", "＝1+1"])
def test_a_formula_gets_an_apostrophe_and_reads_back(value):
    assert text_cell(value) == "'" + value
    assert original_text(text_cell(value)) == value


@pytest.mark.parametrize("value", [
    "+3V3", "-12V", "+5V_USB", "-0.5", "-1.5e-05", "+", "-", "R1", "D+", "'A", "", "a=b"])
def test_an_ordinary_name_or_number_is_unchanged(value):
    assert text_cell(value) == value
    assert original_text(value) == value


def test_none_is_blank_and_a_comma_is_quoted():
    assert csv_row([None, "a,b", 'c"d', 3]) == ',"a,b","c""d",3'


def test_variant_matrix():
    text = format_variant_matrix_csv(
        {"variants": [BAD], "rows": [{"designator": BAD, "cells": [BAD]}]})
    assert _cells(text) == ["Component", "'" + BAD, "'" + BAD, "'" + BAD]


def test_board_stackup():
    cells = _cells(format_stackup_csv({"layers": [
        {"name": BAD, "copper_thickness_mils": 1.4, "dielectric_type": BAD,
         "dielectric_height_mils": 5}]}))
    assert BAD not in cells and cells.count("'" + BAD) == 2


def test_netlist_reads_back_the_names_it_was_given(monkeypatch, tmp_path):
    pins = [{"component": "U1", "pin": "1", "pin_name": "OUT,A", "net": BAD},
            {"component": "U1", "pin": "2", "pin_name": "V", "net": "+3V3"}]

    class _B:
        async def send_command_async(self, command, params=None, timeout=None):
            return {"pins": pins}

    monkeypatch.setattr(project, "get_bridge", lambda: _B())
    out = tmp_path / "n.csv"
    asyncio.run(_tools(project.register_project_tools)["proj_export_netlist"](
        output_path=str(out), net_format="tabular"))
    text = out.read_text(encoding="utf-8")
    cells = _cells(text)
    assert BAD not in cells and "'" + BAD in cells and "+3V3" in cells
    back = parse_tabular_netlist(text)
    assert back["skipped_rows"] == 0
    assert back["nodes"] == [("U1", "1", "OUT,A", BAD), ("U1", "2", "V", "+3V3")]


def test_jlc_files_agree_on_the_designator(monkeypatch, tmp_path):
    class _B:
        async def send_command_async(self, command, params=None, timeout=None):
            return {
                "application.get_open_documents": {
                    "documents": [{"file_path": r"C:\work\B.PcbDoc"}]},
                "pcb.focus_board": {"success": True},
                "pcb.export_coordinates": {"board_name": "B.PcbDoc", "placements": [
                    {"designator": BAD, "footprint": BAD, "comment": BAD,
                     "x": -100, "y": 0, "rotation": 0, "side": "Top"}]},
                "project.get_board_info": {"origin_x": 0, "origin_y": 0},
                "project.get_component_info_batch": {"components": [
                    {"designator": BAD, "parameters": {"LCSC": BAD}}]},
            }[command]

    monkeypatch.setattr(project, "get_bridge", lambda: _B())
    out = asyncio.run(_tools(project.register_project_tools)["proj_export_jlc_assembly"](
        str(tmp_path)))
    assert out["ok"], out
    with open(out["bom_path"], encoding="utf-8", newline="") as fh:
        bom = list(csv.reader(fh))
    with open(out["cpl_path"], encoding="utf-8", newline="") as fh:
        cpl = list(csv.reader(fh))
    assert bom[1] == ["'" + BAD] * 4
    assert cpl[1][:2] == ["'" + BAD, "-2.5400mm"]


def test_kicad_stackup(monkeypatch, tmp_path):
    row = {"name": BAD, "layer": "F.Cu", "type": "copper", "material": BAD,
           "thickness_mm": 0.035, "epsilon_r": None, "loss_tangent": None}

    class _Board:
        def stackup(self):
            return [row]

    monkeypatch.setattr(kicad_board, "_board", lambda: _Board())
    path = tmp_path / "s.csv"
    out = asyncio.run(_tools(kicad_board.register_kicad_board_tools)[
        "kicad_export_stackup_csv"](str(path)))
    assert out["ok"], out
    with open(path, encoding="utf-8", newline="") as fh:
        got = list(csv.reader(fh))
    assert got[1] == ["'" + BAD, "F.Cu", "copper", "'" + BAD, "0.035", "", ""]
    assert out["rows"][0]["name"] == BAD
