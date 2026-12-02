# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""A via's IPC-4761 type is read with its name and can be written.

The type ("Via Features" in Altium's Properties panel) was read as a bare
number, -1 for a via with none, and nothing could write it: a via farm
that should be plugged or filled could only say so in a note. The number
is the position in Altium's own list (checked on AD 26.12 against vias
set by hand), so one table, kept twice (Utils.pas and via_structures.py),
names every number. These guards hold the table, the parse of a name, the
three writers (set_via_properties, add_footprint_vias, rows) and their
order, and the readers' none = 0.
"""

from __future__ import annotations

import asyncio
import re

import pytest

from eda_agent.tools.rows import wire_rows
from eda_agent.tools.rows_rules import _value_check
from eda_agent.via_structures import VIA_STRUCTURES, via_structure_number
from tests.test_handlers_verify_their_outcome import _body, _decommented, _src
from tests.test_library_and_board_reads_writes_2026_10_23 import _tools


def _fn(unit: str, func: str) -> str:
    return _decommented(_body(_src(unit), func))


# --- the table ------------------------------------------------------------------

def test_the_table_is_altiums_list_in_order():
    names = [name for name, _ in VIA_STRUCTURES]
    assert names == ["none", "type1a", "type1b", "type2a", "type2b", "type3a",
                     "type3b", "type4a", "type4b", "type5", "type6a", "type6b",
                     "type7"]
    assert VIA_STRUCTURES[12][1] == "Filling & Capping"
    assert VIA_STRUCTURES[7][1] == "Plugging & Covering"


def test_the_pascal_table_is_the_same_table():
    body = _fn("Utils.pas", "ViaStructureName")
    pascal = dict((int(n), name) for n, name in
                  re.findall(r"N = (\d+) Then Result := '(\w+)'", body))
    assert pascal == {n: name for n, (name, _) in enumerate(VIA_STRUCTURES)}
    label = _fn("Utils.pas", "ViaStructureLabel")
    for _, words in VIA_STRUCTURES:
        assert f"'{words}'" in label, words


@pytest.mark.parametrize("given, number", [
    (0, 0), (5, 5), (12, 12), (12.0, 12), ("5", 5), ("none", 0), ("NONE", 0),
    ("type5", 9), ("Type3a", 5), ("type 3a", 5), ("3a", 5), ("Type-7", 12),
    ("type_6b", 11)])
def test_a_type_is_taken_by_number_or_by_name(given, number):
    assert via_structure_number(given) == number


@pytest.mark.parametrize("given", [13, -1, True, 1.5, "type8", "x", "100", ""])
def test_anything_else_is_refused(given):
    with pytest.raises(ValueError):
        via_structure_number(given)


def test_the_pascal_parse_reads_a_bare_number_as_the_number():
    body = _fn("Utils.pas", "ViaStructureCode")
    digits = body.index("If AllDigits Then")
    prefix = body.index("If Copy(T, 1, 4) = 'type' Then")
    # a bare number is decided before the 'type' prefix is taken off, so
    # '5' is 5 and 'type5' is 9; no StrToInt on more than two digits
    assert digits < prefix
    assert body.index("If Length(T) > 2 Then Exit;") < body.index("N := StrToInt(T);")
    assert "If N <= 12 Then Result := N;" in body


# --- the readers -------------------------------------------------------------

def test_a_via_with_no_structure_reads_none_not_minus_one():
    body = _fn("Utils.pas", "ViaStructureOf")
    assert "If VS = Nil Then\n        Result := 0" in body.replace("\r\n", "\n")
    assert "Result := VS.StructureType;" in body
    assert "'-1'" not in _fn("RowsPadVia.pas", "RowsPVViaStructure")
    json = _fn("PCB.pas", "ViaStructureJson")
    assert "Result := ViaStructureFields(ViaStructureOf(Via));" in json
    assert "JsonInt('structure_type', -1)" not in json


def test_every_reader_names_the_type():
    fields = _fn("Utils.pas", "ViaStructureFields")
    for key in ('"structure_type":', '"structure":', '"structure_label":'):
        assert key in fields
    assert "ViaStructureFields(ViaStructureOf(Via))" in _fn("Library.pas", "LibViaDetailJson")
    assert "ViaStructureFields(ViaStructureOf(Found))" in _fn("Library.pas", "Lib_SetViaProperties")
    get = _fn("RowsPadVia.pas", "RowsPVViaGet")
    assert "'structure':             V := RowsPVViaStructure(Via, True);" in get


# --- the writers -------------------------------------------------------------

def test_the_write_is_read_back():
    body = _fn("Utils.pas", "ViaStructureSet")
    assert body.index("Via.ViaStructureType := N;") < body.index(
        "Result := ViaStructureOf(Via) = N;")


def test_set_via_properties_refuses_a_bad_type_before_finding_the_via():
    body = _fn("Library.pas", "Lib_SetViaProperties")
    refuse = body.index("If StructCode < 0 Then")
    assert refuse < body.index("PcbLib := PCBServer.GetCurrentPCBLibrary;")
    assert "'BAD_PARAM'" in body[refuse:refuse + 200]


def test_set_via_properties_writes_the_type_before_tenting_and_the_mask():
    body = _fn("Library.pas", "Lib_SetViaProperties")
    write = body.index("If Not ViaStructureSet(Found, StructCode) Then Ok := False;")
    assert body.index("Found.SizeOnLayer(eBottomLayer) := WantC;") < write
    assert write < body.index("Found.SetState_IsTenting_Top(")
    assert write < body.index("FoundPad.SetState_Cache := PadCache;")
    assert body.index("PCBM_BeginModify") < write < body.index("PCBM_EndModify")


def test_add_footprint_vias_types_each_via_before_its_mask():
    body = _fn("Library.pas", "Lib_AddFootprintVias")
    made = body.index("Via := AddLibVia(")
    typed = body.index("TypeOk := ViaStructureSet(Via, ViaStructureCode(F));")
    assert made < typed < body.index("ApplyViaMaskOp(Via, Op, UnitsStr)")
    assert body.index("PCBM_BeginModify", made) < typed < body.index("PCBM_EndModify", made)
    assert "If TypeOk Then Inc(Typed) Else Inc(PropFailed);" in body
    assert '\',"typed":\'' in body
    # a bad type refuses the whole op, so no via is made without it
    assert "(F <> '') And (ViaStructureCode(F) < 0)" in _fn("Library.pas", "ViaMaskOpBad")


def test_rows_write_the_type_before_tenting():
    body = _fn("RowsPadVia.pas", "RowsPVViaApply")
    take = body.index("'structure_type':      TypeS := V;")
    write = body.index("Else If Not ViaStructureSet(Via, ViaStructureCode(TypeS)) Then Ok := False;")
    assert take < write < body.index("Via.SetState_IsTenting_Top(")
    assert write < body.index("AsPad.SetState_Cache := Cache;", write)


# --- the Python side ------------------------------------------------------------

def test_set_via_properties_sends_a_name_as_its_number():
    tools, sent, mp = _tools("library")
    try:
        asyncio.run(tools["lib_set_via_properties"](0, 0, structure_type="Type3a"))
    finally:
        mp.undo()
    assert sent[-1][1]["structure_type"] == "5"


def test_set_via_properties_refuses_a_bad_type_without_sending():
    tools, sent, mp = _tools("library")
    try:
        got = asyncio.run(tools["lib_set_via_properties"](0, 0, structure_type="type8"))
    finally:
        mp.undo()
    assert got["success"] is False and "structure_type" in got["error"]
    assert not sent


def test_add_footprint_vias_sends_the_type_on_each_via():
    tools, sent, mp = _tools("library")
    try:
        got = asyncio.run(tools["lib_add_footprint_vias"](
            [{"x": 0, "y": 0, "structure_type": "type7"},
             {"x": 1, "y": 0, "structure_type": 13},
             {"x": 2, "y": 0, "structure_type": 0}],
            units="mm", size=0.5, hole_size=0.25))
    finally:
        mp.undo()
    assert sent[-1][1]["vias"] == ("x=0;y=0;size=0.5;hole_size=0.25;structure_type=12"
                                   "~~x=2;y=0;size=0.5;hole_size=0.25;structure_type=0")
    assert len(got["refused"]) == 1


def test_rows_take_a_name_and_check_the_range():
    wired = wire_rows([{"id": "1", "?structure_type": "none", "structure_type": "type6a"}],
                      {"structure_type": "i"}, "mm")
    assert wired[0]["structure_type"] == "10" and wired[0]["?structure_type"] == "0"
    with pytest.raises(ValueError):
        wire_rows([{"id": "1", "structure_type": "type9"}], {"structure_type": "i"}, "mm")
    check = _value_check("pcb", "via")
    assert check("structure_type", "12") == ""
    assert "0 (none) to 12" in check("structure_type", "13")
