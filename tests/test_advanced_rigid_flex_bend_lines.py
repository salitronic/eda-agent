# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""In Advanced rigid-flex mode the board keeps every bend line in one list
of its own; Altium empties the regions' lists whenever it brings them up to
date, and a region rebuild empties the board's list (#544). Reads, adds,
changes and deletes act on the board's list, and every rebuild keeps it."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
UNITS = {p.name: p.read_text(encoding="utf-8-sig")
         for p in ALTIUM.glob("*.pas") if p.name != "Altium_MCP.pas"}
PCB = UNITS["PCB.pas"]
GENERIC = UNITS["PCBGeneric.pas"]


def _routine(text: str, name: str) -> str:
    at = re.search(rf"(Function|Procedure) {name}\(", text).start()
    return text[at:text.index("\nEnd;", at)]


def test_every_region_rebuild_keeps_the_bend_lines():
    keeper = _routine(GENERIC, "FlexRebuildRegions")
    for unit, text in UNITS.items():
        for m in re.finditer(r"RebuildSplitBoardRegions\(", text):
            line_start = text.rfind("\n", 0, m.start()) + 1
            line = text[line_start:text.index("\n", m.start())]
            if line.lstrip().startswith("{"):
                continue
            assert text[line_start:m.start()] in keeper, (unit, line)
    assert "FlexSaveBends(Board, L);" in keeper
    assert "FlexRestoreBends(Board, L);" in keeper


def test_the_outline_refresh_goes_through_the_keeper():
    body = _routine(GENERIC, "RefreshBoardOutline")
    assert "FlexRebuildRegions(Board, True);" in body


def test_advanced_mode_reads_the_board_list():
    regions = _routine(PCB, "FlexRegionsJson")
    assert "FlexAdvBendsJson(Board, Reg)" in regions
    state = _routine(PCB, "FlexStateJson")
    assert "JsonBool('rigid_flex_advanced'" in state
    assert "FlexAdvBendsJson(Board, Nil)" in state


@pytest.mark.parametrize("snippet", [
    "Before := Outline.GetState_BendingLinesCount;",
    "BL := FlexAdvBendAt(Board, Reg, Idx)",
    "Outline.DeleteBendingLine(BL);",
    "Unplaced := Adv And (LowerCase(RegName) = '#unplaced');",
    "Lost := FlexRebuildRegions(Board, False);",
    "JsonInt('bend_lines_not_restored', Lost)",
])
def test_the_handler_acts_on_the_board_list(snippet):
    assert snippet in _routine(PCB, "PCB_BoardRegions")


def test_no_probe_left_in_the_handler():
    assert "FlexProbe" not in PCB
    assert "'probe'" not in _routine(PCB, "PCB_BoardRegions")
