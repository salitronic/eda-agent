# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Generic via tenting switches a rule-driven mask to manual and reads back.

Measured on AD 26.11: obj_modify on eViaObject with IsTenting_Top=true and
IsTenting_Bottom=true reported matched:254 with zero failures while every
rule-driven via stayed false on readback. PCB_SetViaTenting and RowsPadVia
already switch Cache.SolderMaskExpansionValid to eCacheManual first;
SetPCBProperty in PCBGeneric.pas did neither that nor readback verification.
Also accepts UniqueId alongside UniqueID (matching SourceUniqueId casing).
"""
from __future__ import annotations

from pathlib import Path

from tests.pascal_source import load, strip_comments

_PCBG = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCBGeneric.pas"


def test_generic_via_tenting_goes_manual_and_reads_back():
    fns = load(_PCBG, minimum=20)
    manual = strip_comments(fns["PCBManualMask"])
    assert "Cache.SolderMaskExpansionValid <> eCacheManual" in manual
    assert "Cache.SolderMaskExpansionValid := eCacheManual;" in manual
    assert "AsPrim.SetState_Cache := Cache;" in manual

    verify = strip_comments(fns["PCBTentOk"])
    assert "Via.IsTenting_Top = Want" in verify
    assert "Via.IsTenting_Bottom = Want" in verify

    setter = strip_comments(fns["SetPCBProperty"])
    for side, flag in (("Top", "True"), ("Bottom", "False")):
        start = setter.index(f"Else If PropName = 'IsTenting_{side}' Then")
        branch = setter[start:setter.index("Else If", start + 10)]
        assert branch.index("PCBManualMask(Via);") < branch.index(
            f"Via.IsTenting_{side} := StrToBool(Value);")
        assert f"Refused := Not PCBTentOk(Via, {flag}, Value);" in branch


def test_unique_id_case_alias_is_readable_allowed_and_listed():
    fns = load(_PCBG, minimum=20)
    assert "Else If PropName = 'UniqueId' Then Result := Obj.UniqueID" in strip_comments(
        fns["GetPCBProperty"])
    assert "(PropName = 'UniqueId')" in strip_comments(fns["IsKnownPCBProperty"])
    assert "UniqueId," in strip_comments(fns["KnownPCBPropertyList"])
