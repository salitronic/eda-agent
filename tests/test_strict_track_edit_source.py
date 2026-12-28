# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Guards for the native side of strict width changes."""
from pathlib import Path

import pytest

from tests.pascal_source import load


@pytest.fixture(scope="module")
def pcb():
    return load(Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas")


def test_journal_ignores_only_confirmed_zero_writes():
    form = load(Path(__file__).resolve().parents[1] / "scripts" / "altium" / "StatusForm.pas")
    body = form["EdAfterCommand"]
    guard = body.index("(Command = 'pcb.strict_track_widths') And (Tag <> 'EXCEPTION')")
    zero = body.index('"attempted":0,"applied":0,"verified":0,"modified":false', guard)
    assert guard < zero < body.index("Then Exit;", zero) < body.index("Marked := EdMarkResolved", zero)


def test_strict_width_is_independent_and_requires_a_focused_board(pcb):
    dispatch = pcb["HandlePCBCommand"]
    assert "'strict_track_widths':     Result := PCB_StrictTrackWidths(Params, RequestId, False)" in dispatch
    assert "'get_track_width_preview': Result := PCB_StrictTrackWidths(Params, RequestId, True)" in dispatch
    assert "PreviewOnly And (Mode <> 'preview')" in pcb["PCB_StrictTrackWidths"]
    assert "StrictTrackWidths" not in pcb["PCB_ApplyFreePrimitives"]
    body = pcb["PCB_StrictTrackWidths"]
    plan = body.index("Why := StrictWidthPlan(")
    match = body.index("Why := StrictWidthFind(")
    edit = body.index("PcbBeginEdit(0)")
    for gate in ("LooksAbsolutePath(Expected)", "LooksAbsolutePath(Path)", "Requested <= 0",
                 "Actual := FrontPCBBoardPath(0)", "UpperCase(Actual) <> UpperCase(Expected)",
                 "GetPCBBoardForMutation(Why)", "UpperCase(Board.FileName) <> UpperCase(Expected)",
                 "Lines.Count <> Requested"):
        assert body.index(gate) < plan
    assert plan < match < body.index("Rows.Count <> Requested") < edit
    assert match < body.index("UpperCase(FrontPCBBoardPath(0))") < edit
    assert match < body.index("If (Why = '') And (Mode = 'apply') Then") < edit


def test_plan_checks_fields_and_reversed_duplicates_before_matching(pcb):
    plan = pcb["StrictWidthPlan"]
    assert plan.count("If Not StrictWidthNumber(Rest,") == 6
    assert "IntToStr(Value) = S" in pcb["StrictWidthNumber"]
    for gate in ("(OldW <= 0)", "(NewW <= 0)", "(OldW = NewW)", "(Pos(#9, Rest) > 0)",
                 "ResolveLayerIdCached", "If Keys.IndexOf(Key) >= 0 Then Exit"):
        assert plan.index(gate) < plan.index("Keys.Add(Key)")
    assert "Starts.Add(IntToStr(X1))" in plan and "Starts.Add(IntToStr(X2))" in plan
    key = pcb["StrictWidthKey"]
    assert "[LayerNo, X1, Y1, X2, Y2]" in key and "[LayerNo, X2, Y2, X1, Y1]" in key


def test_match_checks_whole_walk_for_duplicates_without_mutation(pcb):
    find = pcb["StrictWidthFind"]
    assert "While Prim <> Nil Do" in find
    assert find.index("If Rows.IndexOf(IntToStr(I)) >= 0") < find.index("Matches.Add(Prim)")
    assert find.index("StrictWidthCheck(") < find.index("Matches.Add(Prim)")
    assert find.index("Board.BoardIterator_Destroy(Iter)") < find.index("If Rows.IndexOf(IntToStr(I)) < 0")
    assert "BeginModify" not in find and "Track.Width :=" not in find
    check = pcb["StrictWidthCheck"]
    for field in ("Prim.InComponent", "Prim.InPolygon", "Prim.InDimension", "Prim.IsKeepout",
                  "Not Prim.Moveable", "Prim.Net.Name <> NetName", "IntToStr(Track.Width) <> WidthText",
                  "StrictWidthKey(Track.X1, Track.Y1, Track.X2, Track.Y2, Track.Layer) <> Key"):
        assert field in check


def test_one_batch_and_two_readbacks_with_failure_counters(pcb):
    body = pcb["PCB_StrictTrackWidths"]
    assert body.count("PcbBeginEdit(0)") == body.count("PcbEndEdit(0)") == 1
    assert body.count("Track.Width :=") == 1
    assert body.count("Prim := Matches.Items[J]") == 2 and "Matches.Free" not in body
    assert body.index("OldWidths[I]") < body.index("Inc(Attempted)") < body.index("Track.BeginModify")
    assert body.index("Track.Width :=") < body.index("Inc(Applied)") < body.index("Track.EndModify")
    read = "StrictWidthCheck(Prim, Keys[I], Nets[I], NewWidths[I])"
    assert body.index("Track.EndModify") < body.index(read) < body.index("PcbEndEdit(0)")
    assert body.index("PcbEndEdit(0)") < body.rindex(read) < body.index("Inc(Verified)")
    assert "Altium exception while " in body
    for field in ("ok", "requested", "matched", "attempted", "applied", "verified", "modified", "row", "reason"):
        assert f"'{field}'" in body
