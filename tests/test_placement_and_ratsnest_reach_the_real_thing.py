# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Placement loads the footprint from the named PcbLib, and reanalysis
reaches every net.

Measured on AD 26.12: LoadFromLibrary with SourceComponentLibrary finds
the footprint by name among the installed libraries, so a PcbLib that
is not installed gave an empty part (two texts, no pads), reported as
placed. The FileName key loads from the file itself.

Reanalysis that started from the stored connection lines could not
bring back a line that was gone: a net with an open connection and no
line read as joined, before and after.

A part moved with only the BeginModify and EndModify messages kept its
connection lines, and the count of open ones, where its pads had been.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.pascal_source import load

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


@pytest.fixture(scope="module")
def funcs():
    return load(_PCB)


def _loads_through_helper(body: str) -> bool:
    """The part is loaded by LoadFootprintInto, and a failed load
    destroys it before anything is added to the board."""
    m = re.search(r"If\s+Not\s+LoadFootprintInto\(Comp,[^)]*\)\s+Then\s+Begin(.*?)End;",
                  body, re.S | re.I)
    if not m:
        return False
    branch = m.group(1)
    return "DestroyPCBObject(Comp)" in branch and "AddPCBObject" not in branch


@pytest.mark.parametrize("name", ["PCB_PlaceComponent", "PCB_PlaceComponents"])
def test_placement_refuses_a_part_without_its_footprint(funcs, name):
    body = funcs[name]
    assert _loads_through_helper(body), (
        f"{name} must load through LoadFootprintInto and destroy a part "
        f"that came without primitives")
    assert "LoadFromLibrary" not in body, (
        f"{name} calls LoadFromLibrary itself; only LoadFootprintInto "
        f"tries the keys in order")


def test_the_guard_sees_the_old_load():
    old = ("Comp.Board := Board;\n"
           "LoadStr := 'SourceLibReference=' + LibRef + '|FootPrint=' + Footprint;\n"
           "Comp.LoadFromLibrary(LoadStr);\nBoard.AddPCBObject(Comp);\n")
    assert not _loads_through_helper(old)
    added_anyway = ("If Not LoadFootprintInto(Comp, F, R, P) Then\nBegin\n"
                    "    Board.AddPCBObject(Comp);\nEnd;\n")
    assert not _loads_through_helper(added_anyway)


def test_the_file_key_is_tried_first(funcs):
    body = funcs["LoadFootprintInto"]
    file_key = body.find("|FileName=")
    name_key = body.find("SourceComponentLibrary=")
    assert file_key > 0 and name_key > 0, (
        "LoadFootprintInto keeps both keys: FileName for a PcbLib, "
        "SourceComponentLibrary for an IntLib or DbLib")
    assert file_key < name_key


def test_reanalysis_walks_the_nets_not_the_lines(funcs):
    body = funcs["ReanalyzeConnectedNets"]
    assert re.search(r"MkSet\(\s*eNetObject\s*\)", body)
    assert "eConnectionObject" not in body
    assert "AnalyzeNet" in body


def test_a_moved_part_takes_its_lines_along(funcs):
    moved = re.compile(r"\b(Comp|CmpDst|Dst)\.(?:MoveByXY\(|x := Src\.)")
    movers = {n: b for n, b in funcs.items() if moved.search(b)}
    assert {"PCB_BatchMoveComponents", "PCB_CopyComponentPlacement"} <= set(movers)
    for name, body in movers.items():
        move = moved.search(body)
        begin = body.find(f"{move.group(1)}.BeginModify;")
        end = body.find(f"{move.group(1)}.EndModify;")
        assert 0 < begin < move.start() < end, name
