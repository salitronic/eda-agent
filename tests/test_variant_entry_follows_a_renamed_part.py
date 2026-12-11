# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Writing a part's variant entry rewrites the entry's designator text when
the part was renamed after the entry was made. The old text stayed, and the
variant matrix and ERC read it as the part that took the old name (#543)."""
from __future__ import annotations

from pathlib import Path

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
PROJECT = (ALTIUM / "Project.pas").read_text(encoding="utf-8-sig")


def _routine(name: str) -> str:
    at = PROJECT.index(f"Function {name}(")
    return PROJECT[at:PROJECT.index("\nEnd;", at)]


def test_the_helper_writes_only_a_different_designator():
    body = _routine("RefreshVariationDesignator")
    assert body.index("If Old = Desig Then Exit;") < body.index(
        "CompVar.DM_SetPhysicalDesignator(Desig);")


def test_the_variation_setter_refreshes_an_existing_entry():
    body = _routine("Proj_SetComponentVariation")
    created = body.index("CompVar := Variant.DM_AddComponentVariation;")
    refreshed = body.index("Else WasDesig := RefreshVariationDesignator(CompVar, CompDesig);")
    kind = body.index("CompVar.DM_SetVariationKind(Kind);")
    assert created < refreshed < kind
    # The text written is the part's own, not the caller's spelling.
    assert "CompVar.DM_SetPhysicalDesignator(CompDesig);" in body
    assert "JsonStr('designator_was', WasDesig)" in body


def test_the_parameter_setter_refreshes_only_the_parts_own_entry():
    body = _routine("Proj_SetParameterVariation")
    guard = body.index(
        "If (CompVar <> Nil) And (CompVar.DM_UniqueId = BaseComponentUniqueId(Comp.DM_UniqueId)) Then")
    assert body.index("'NOT_FITTED'") < guard < body.index(
        "RefreshVariationDesignator(CompVar, Comp.DM_PhysicalDesignator)")
    # Defined before its callers: DelphiScript has no forward declaration.
    assert PROJECT.index("Function RefreshVariationDesignator(") < PROJECT.index(
        "Function Proj_SetComponentVariation(")
