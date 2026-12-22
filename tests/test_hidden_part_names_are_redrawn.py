# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Hiding part names tells the editor that the parts changed.

On AD 23.3.1 pcb_set_text_visibility hid 344 designators: every part read
NameOn false and the file held it, while Altium went on drawing the names
of the parts that had not been moved since, and the document showed no
unsaved change. NameOn was written without the BeginModify / EndModify
pair every other writer of it sends.
"""
from __future__ import annotations

from pathlib import Path

from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


def _body():
    return functions(strip_comments(_PAS.read_text(encoding="utf-8")))["PCB_SetTextVisibility"]


def test_both_writes_are_inside_one_modify_pair():
    body = _body()
    begin, end = body.index("PCBM_BeginModify"), body.index("PCBM_EndModify")
    for write in ("Comp.NameOn := NamesOn;", "Comp.CommentOn := CommentsOn;"):
        assert body.count(write) == 1 and begin < body.index(write) < end
    # Closed whatever a write does: an open modify would hold the part.
    assert "Finally" in body[body.index("Comp.CommentOn := CommentsOn;"):end]


def test_a_part_already_as_asked_is_not_touched():
    body = _body()
    gate = body.index("If ChangeName Or ChangeComment Then")
    assert body.index("ChangeName := SetNames And (Comp.NameOn <> NamesOn);") < gate
    assert body.index("ChangeComment := SetComments And (Comp.CommentOn <> CommentsOn);") < gate
    assert gate < body.index("PCBM_BeginModify")


def test_the_board_is_marked_changed_only_when_something_was():
    body = _body()
    mark = body.index("MarkDocDirtyByPath(Board.FileName);")
    assert "(UpdatedNames > 0) Or (UpdatedComments > 0)" in body[mark - 120:mark]
    assert body.index("PcbEndEdit(0);") < mark
