# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Stitching vias looked at tracks, arcs, pads and vias only.

A ground via could land in another net's fill or solid region, a short, in
a keep-out drawn as either, or in a slot, and was counted as placed.
"""
from __future__ import annotations

import re
from pathlib import Path

PCB = (Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas").read_text(
    encoding="utf-8", errors="replace")


def _body(name: str) -> str:
    start = re.search(rf"^Function {name}\b", PCB, re.M).start()
    return PCB[start:PCB.index("\nEnd;", start)]


def test_both_searches_ask_for_fills_and_regions():
    sets = re.findall(r"AddFilter_ObjectSet\(MkSet\((.*?)\)\)", _body("PCB_PlaceStitchingVias"), re.S)
    assert len(sets) == 2
    for kinds in sets:
        assert {"eFillObject", "eRegionObject", "eTrackObject", "eArcObject",
                "ePadObject", "eViaObject"} <= set(re.findall(r"e\w+Object", kinds))


def test_a_shape_that_blocks_is_measured_not_boxed():
    body = _body("PCB_PlaceStitchingVias")
    asked = body.index("If StitchShapeBlocks(Hit, NetName) Then")
    assert body.index("HasHit := StitchShapeNear(Hit, PX, PY, ViaSize Div 2 + Clearance)") > asked
    # Before the net test for tracks, which a no-net shape would also meet.
    assert asked < body.index("HasHit := StitchNear(Hit")


def test_which_shapes_block():
    body = _body("StitchShapeBlocks")
    # Poured copper is let through before anything else is asked.
    order = [body.index(s) for s in (
        "If Prim.InPolygon Then Exit;", "eRegionKind_BoardCutout", "Prim.IsKeepout",
        "If Not PcbCheckIsCopper(Prim) Then Exit;", "<> eRegionKind_Copper Then Exit",
        "Prim.Net.Name <> NetName")]
    assert order == sorted(order)
