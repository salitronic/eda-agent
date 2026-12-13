# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Offline guards for the unrouted count. The actual ratsnest needs Altium.

On Altium Designer 26.8.1 build 31, Board.AnalyzeNet could clear the
only line on a two-pad open net. Looking up nets by their existing
connection lines then skipped that net on the next call.
"""
from pathlib import Path

from tests.pascal_source import load

_PCB = load(Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas")
_REBUILD = " ".join(_PCB["ReanalyzeConnectedNets"].split())


def test_reanalysis_finds_nets_even_when_no_lines_are_stored():
    assert "MkSet(eNetObject)" in _REBUILD
    assert "eConnectionObject" not in _REBUILD
    assert "Board.AnalyzeNet" not in _REBUILD


def test_hidden_nets_are_checked_before_any_rebuild():
    before, edit = _REBUILD.split("PcbBeginEdit(0);")
    assert "Result := False;" in before
    assert "If Iter = Nil Then Exit;" in before
    assert "If Net = Nil Then Exit;" in before
    assert "If Not Net.ConnectsVisible Then Exit;" in before
    assert "Net.Rebuild" not in before
    assert "Net.ConnectivelyInValidate; Net.Rebuild;" in edit
    assert "Finally PcbEndEdit(0); End; Result := True;" in edit


def test_failed_reanalysis_exits_before_counting_stored_lines():
    handler = " ".join(_PCB["PCB_GetUnroutedNets"].split())
    before, count = handler.split("Iterator := Board.BoardIterator_Create;")
    assert "If Reanalyze Then Begin If Not ReanalyzeConnectedNets(Board) Then" in before
    assert handler.count("ReanalyzeConnectedNets(") == 1
    assert "Exit;" in before.split("'CONNECTIVITY_REBUILD_INCOMPLETE'")[1]
    assert "Obj.ObjectId = eConnectionObject" in count
