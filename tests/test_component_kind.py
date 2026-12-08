# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A component's ComponentKind is read and written by the same seven names,
on schematic and board components only."""
from __future__ import annotations

import re
from pathlib import Path

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
GENERIC = (ALTIUM / "Generic.pas").read_text(encoding="utf-8-sig")
UTILS = (ALTIUM / "Utils.pas").read_text(encoding="utf-8-sig")
PCB = (ALTIUM / "PCBGeneric.pas").read_text(encoding="utf-8-sig")


def _routine(name: str, text: str = GENERIC) -> str:
    at = text.index(f"Function {name}(")
    return text[at:text.index("\nEnd;", at)]


def test_the_names_read_are_the_names_written():
    read = dict(re.findall(r"Kind = (eComponentKind_\w+) Then Result := '(\w+)'",
                           _routine("ComponentKindName", UTILS)))
    written = {k: n for n, k in re.findall(
        r"N = '(\w+)' Then Result := (eComponentKind_\w+)", _routine("ComponentKindOf", UTILS))}
    assert read == written and len(read) == 7
    assert "standard_no_bom" in read.values() and "jumper" in read.values()


def test_the_property_is_gated_read_and_written_on_components_only():
    gate = _routine("UnsupportedSchProperty")
    assert "(PropName = 'ComponentKind'))\n                    And (Obj.ObjectId <> eSchComponent)" in gate
    getter = _routine("GetSchPropertyGated")
    assert "Result := ComponentKindName(Comp.ComponentKind)" in getter
    setter = _routine("SetSchProperty")
    branch = setter[setter.index("Else If PropName = 'ComponentKind' Then"):]
    assert branch.index("If ComponentKindOf(Value) < 0 Then") < branch.index(
        "Comp.ComponentKind := ComponentKindOf(Value);") < branch.index(
        "If Comp.ComponentKind <> ComponentKindOf(Value) Then WroteOK := False;")


def test_the_names_are_defined_before_the_board_unit_uses_them():
    # A DelphiScript routine called before its definition is undeclared;
    # the board and schematic units both come after Utils in the build.
    build = (ALTIUM / "build.py").read_text(encoding="utf-8")
    assert build.index("'Utils.pas'") < build.index("'PCBGeneric.pas'")
    assert "Function ComponentKindName(" not in GENERIC + PCB


def test_a_board_component_reads_and_writes_it_too():
    getter = _routine("GetPCBProperty", PCB)
    branch = getter[getter.index("Else If PropName = 'ComponentKind' Then"):]
    assert "If Oid = eComponentObject Then Begin Comp := Obj; Result := ComponentKindName("         "Comp.ComponentKind); End;" in branch[:300]
    setter = _routine("SetPCBProperty", PCB)
    branch = setter[setter.index("Else If PropName = 'ComponentKind' Then"):]
    branch = branch[:branch.index("Else If PropName = 'Rotation' Then")]
    assert "If Oid = eComponentObject Then" in branch
    assert branch.index("If ComponentKindOf(Value) < 0 Then Refused := True") < branch.index(
        "Comp.ComponentKind := ComponentKindOf(Value);") < branch.index(
        "If Comp.ComponentKind <> ComponentKindOf(Value) Then Refused := True;")
    assert "Else Matched := False;" in branch
