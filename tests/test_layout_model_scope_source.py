# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Guards for the scoped layout reader on the Altium side of the bridge."""
from pathlib import Path

import pytest

from tests.pascal_source import load


@pytest.fixture(scope="module")
def pcb():
    return load(Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas")


def test_scope_checks_the_document_before_accessing_any_geometry(pcb):
    body = pcb["PCB_GetLayoutModel"]
    first_read = body.index("Body := LmBoardSection")
    for check in ("ExtractJsonValue(Params, 'scope_version') <> '1'",
                  "LooksAbsolutePath(ExpectFile)", "ActualFile := Board.FileName",
                  "'WRONG_DOCUMENT_FOCUSED'", "MinX > MaxX", "MinY > MaxY"):
        assert body.index(check) < first_read
    assert "If Scoped And (KindOne = 'grouped')" in body
    assert """If Scoped Then Body := '"scope_version":1,"file":"' + EscapeJsonString(ActualFile)""" in body


def test_extent_overlap_includes_crossings_touching_edges_and_unknown_bounds(pcb):
    scope = pcb["LmScopeBounds"]
    assert "R := Prim.BoundingRectangle" in scope
    for condition in ("R.Right >= MinX", "R.Left <= MaxX", "R.Top >= MinY", "R.Bottom <= MaxY"):
        assert condition in scope
    assert "[R.Left, R.Bottom, R.Right, R.Top]" in scope
    fallback = scope.split("Except")[-1]
    assert "Result := True" in fallback and "Bounds := 'null'" in fallback


def test_spatial_search_still_checks_exact_bounds_and_keeps_group_objects(pcb):
    guard = pcb["LmCanUseArea"]
    for axis in ("X", "Y"):
        assert f"Min{axis} > -MAX_INT" in guard
        assert f"Max{axis} < MAX_INT" in guard
    for section in ("Pads", "Copper"):
        walk = pcb[f"Lm{section}Section"]
        start = walk.index("SIter := Board.SpatialIterator_Create")
        area = walk.index("SIter.AddFilter_Area(MinX - 1, MinY - 1, MaxX + 1, MaxY + 1)")
        assert walk.index("Scoped And UseBox And LmCanUseArea(") < start < area
        assert area < walk.index("SIter.FirstPCBObject") < walk.index("LmScopeBounds(")
        assert walk.index("SIter.NextPCBObject") < walk.index("Board.SpatialIterator_Destroy(SIter)")
    copper = pcb["LmCopperSection"]
    assert "(Kind <> 'polygon') And (Kind <> 'all')" in copper
    assert "(Kind <> 'via')" in copper
    assert "SIter.AddFilter_ObjectSet(MkSet(eViaObject))" not in copper
    assert "GetLayerString(OnLayer) <> 'Unknown'" in copper
    assert "SpatialIterator_Create" not in pcb["LmComponentsSection"]


def test_routes_walk_nets_once_and_bounds_only_skips_detail(pcb):
    copper = pcb["LmCopperSection"]
    assert copper.count("NetIter := Board.BoardIterator_Create") == 1
    assert copper.index("Nets.IndexOf(RouteNet.Name)") < copper.index("RouteNet.GroupIterator_Create")
    assert "GIter.AddFilter_ObjectSet(MkSet(eTrackObject, eArcObject, eViaObject))" in copper
    assert "RouteNet.GroupIterator_Destroy(GIter)" in copper
    assert "Board.BoardIterator_Destroy(NetIter)" in copper
    for section, detail in (("Copper", "LmRegionShapeFast(Region)"),
                            ("Pads", "Pad.StackShapeOnLayer"), ("Components", "Comp.GroupIterator_Create")):
        body = pcb[f"Lm{section}Section"]
        assert body.index("If BoundsOnly Then") < body.index(detail)


def test_scope_filters_before_paging_and_detail_reads(pcb):
    assert "Trim(SplitNextComma(Raw))" in pcb["LmScopeNames"]
    for section, owner, primitive, page, detail in (
        ("Components", "Comp.Name.Text", "Comp", "Idx > Offset", "Comp.GroupIterator_Create"),
        ("Pads", "LmOwner(Pad)", "Pad", "Idx >= Offset", "Pad.StackShapeOnLayer"),
        ("Copper", "Obj.Component.Name.Text", "Obj", "If Idx >= Offset", "Oid := Obj.ObjectId"),
    ):
        body = pcb[f"Lm{section}Section"]
        before_bounds = body.index(f"LmScopeBounds({primitive},")
        assert body.index(f"Refs.IndexOf({owner})") < before_bounds
        assert before_bounds < body.index(page) < body.index("More := True") < body.index(detail)
        if section != "Components":
            assert body.index("Nets.IndexOf(") < before_bounds
    copper = pcb["LmCopperSection"]
    assert copper.index("NetObj := PourOwner.Net") < copper.index("LmScopeBounds(Obj,")
    assert copper.index("LastPourCommon := Common;") < copper.index('If Scoped Then Common := \',"bounds":')
