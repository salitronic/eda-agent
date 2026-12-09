# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A read never rebuilds the board outline. On a rigid-flex board the
rebuild remade the board regions from the outline alone, one region with
no split or bend lines, and the next save kept the loss (#544)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
PCB = (ALTIUM / "PCB.pas").read_text(encoding="utf-8-sig")
GENERIC = (ALTIUM / "Generic.pas").read_text(encoding="utf-8-sig")


def _routine(name: str, text: str) -> str:
    at = text.index(f"Function {name}(")
    return text[at:text.index("\nEnd;", at)]


READS = {
    "PCB_GetBoardOutline": PCB,
    "PCB_GetBoardStatistics": PCB,
    "LmBoardSection": PCB,
    "Gen_GetPcbGeometry": GENERIC,
    # Places pads but never reshapes the board; it only needs the extents.
    "PCB_PlaceThievingPads": PCB,
}


@pytest.mark.parametrize("name", sorted(READS))
def test_the_handler_does_not_rebuild_the_outline(name):
    body = _routine(name, READS[name])
    assert not re.search(r"Outline\.(Rebuild|Invalidate|Validate)\b", body)
    assert "RebuildSplitBoardRegions" not in body
    assert "RefreshBoardOutline" not in body


@pytest.mark.parametrize("name", ["PCB_GetBoardStatistics", "PCB_PlaceThievingPads"])
def test_the_size_comes_from_the_outline_vertices(name):
    # The cached BoundingRectangle the rebuild refreshed went stale after a
    # reshape; the vertices do not.
    body = _routine(name, PCB)
    assert "OutlineExtents(Outline, EL, EB, ER, ET);" in body
    assert not re.search(r"BR\.(Left|Right|Top|Bottom)\s*[+-]", body)
