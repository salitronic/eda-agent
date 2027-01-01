# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Stitching vias looked at tracks, arcs, pads and vias only.

A ground via could land in another net's fill or solid region, a short, in
a keep-out drawn as either, or in a slot, and was counted as placed.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from eda_agent.tools import pcb as pcb_tools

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
    # Poured copper is let through before anything else is asked, and so is
    # the cutout kind: the board's own shape is a region of it.
    order = [body.index(s) for s in (
        "If Prim.InPolygon Then Exit;",
        "If Region.Kind = eRegionKind_BoardCutout Then Exit;", "Prim.IsKeepout",
        "If Not PcbCheckIsCopper(Prim) Then Exit;", "<> eRegionKind_Copper Then Exit",
        "Prim.Net.Name <> NetName")]
    assert order == sorted(order)


def test_a_region_is_read_from_contours_that_count_from_0():
    body = _body("StitchShapeNear")
    assert "Shape := Region.GeometricPolygon;" in body and "Shape.Contour(K)" in body
    assert "Region.MainContour" not in body


def _box(x1, y1, x2, y2):
    return [[x * 10000, y * 10000] for x, y in ((x1, y1), (x2, y1), (x2, y2), (x1, y2))]


def _stitch(monkeypatch, regions, **args):
    """The points sent for a 1000 x 1000 mil board with these cutout regions."""
    sent, tools = {}, {}

    class _Mcp:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

        def __getattr__(self, n):
            return lambda *a, **k: (lambda fn: fn)

    class _Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent[command] = params
            if command == "pcb.get_board_outline":
                return {"vertices": [{"kind": "line", "x": x, "y": y}
                                     for x, y in ((0, 0), (1000, 0), (1000, 1000), (0, 1000))]}
            if command == "pcb.get_layout_model":
                if regions is None:
                    raise RuntimeError("no such section")
                return {"copper": [{"k": "region", "cutout": True, "pts": r} for r in regions]}
            return {"placed": 1}

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: _Bridge())
    pcb_tools.register_pcb_tools(_Mcp())
    out = asyncio.run(tools["pcb_place_stitching_vias"](net="GND", spacing_mils=100, **args))
    points = sent.get("pcb.place_stitching_vias", {}).get("points", "")
    return out, {tuple(float(v) for v in p.split(",")) for p in points.split(";") if p}


def test_the_region_that_is_the_board_does_not_empty_it(monkeypatch):
    _, plain = _stitch(monkeypatch, [])
    out, points = _stitch(monkeypatch, [_box(0, 0, 1000, 1000)])
    assert points == plain and len(points) == 81
    assert "cutouts_unread" not in out


def test_no_point_goes_in_a_cutout_or_at_its_edge(monkeypatch):
    out, points = _stitch(monkeypatch, [_box(0, 0, 1000, 1000), _box(380, 380, 620, 520)])
    assert not points & {(x, y) for x in (400, 500, 600) for y in (400, 500)}
    assert {(300, 400), (700, 500), (500, 600)} <= points
    assert out["outside_board"] == 121 - len(points) == 40 + 6


def test_cutouts_that_cannot_be_read_are_said(monkeypatch):
    out, points = _stitch(monkeypatch, None)
    assert len(points) == 81 and "no such section" in out["cutouts_unread"]
