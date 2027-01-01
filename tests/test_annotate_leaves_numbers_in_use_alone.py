# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""proj_annotate does not give out a number that is in use.

A locked part was counted and forgotten, so with R1 locked the first other
resistor became R1 as well. The same went for parts on a sheet that is not
loaded. An unlocked sub-part of a locked device stays with that device.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.pascal_source import load

_PROJECT_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Project.pas"


@pytest.fixture(scope="module")
def body() -> str:
    return " ".join(load(_PROJECT_PAS, minimum=10)["Proj_Annotate"].split())


def test_a_locked_designator_is_noted_and_its_number_passed_over(body):
    locked = body.index("If Comp.DesignatorLocked Then Begin Inc(SkipCount);")
    assert locked < body.index("Taken.Add(OldText);", locked) < body.index("CompList.Add(Comp);")
    skip = body.index("While Taken.IndexOf(TmpPrefix + IntToStr(CounterVal)) >= 0 Do Inc(CounterVal);")
    assert skip < body.index("PrefixCounters.Add(TmpPrefix + '=' + IntToStr(CounterVal))")
    assert skip < body.index("NewDesText := TmpPrefix + IntToStr(CounterVal);")


def test_the_numbers_on_a_sheet_that_is_not_loaded_are_in_use(body):
    unloaded = body.index("If SchDoc = Nil Then Begin For J := 0 To Doc.DM_ComponentCount - 1 Do")
    assert unloaded < body.index("Taken.Add(DmComp.DM_LogicalDesignator);") \
        < body.index("Inc(ProcessedDocs);")


def test_a_device_in_use_is_known_by_its_library_reference_and_sub_parts(body):
    assert "FixLib.Add(DmComp.DM_LibraryReference + '/');" in body
    assert "FixLib.Add(Comp.LibReference + '/' + Comp.DesignItemId);" in body
    claim = body[body.index("Claimed.Add(Hit);"):body.index("Claimed[I] := OldText;")]
    assert "(FixDes[J] = OldText)" in claim
    assert "Copy(PartKeys[I], 1, Length(FixLib[J])) = FixLib[J]" in claim
    # A second copy of a sub-part the device has is another device.
    assert "Pos(',' + PartIds[I] + ',', Hit) = 0" in claim


def test_kept_designators_are_settled_before_any_number_is_given(body):
    assert body.index("Claimed[I] := OldText;") < body.index("Hit := Claimed[I];") \
        < body.index("While Taken.IndexOf(")
    # A sub-part still at "?" is not put into a locked device.
    assert "(Copy(OldText, Length(OldText), 1) = '?') Then Continue;" in body


def test_an_unknown_order_is_refused_before_anything_is_read(body):
    assert body.index("'INVALID_PARAM'") < body.index("SmartCompile(Project);")
    for word in ("none", "down_then_across", "up_then_across", "across_then_down",
                 "across_then_up"):
        assert f"(Order <> '{word}')" in body, word


def test_the_lists_are_freed(body):
    for name in ("Taken", "FixDes", "FixLib", "FixIds", "Claimed"):
        assert f"{name}.Free;" in body, name
