# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The copper layer count the fab export check reads counts internal planes.

PCB_GetFabStats once counted only the top, bottom and inner signal layers,
so a 4-layer board with two planes read as 2 layers and a 6-layer board
with three planes read as 3. The check then refused a 6-layer board that
a fab builds, and passed a 4-layer board against a fab that builds only
two layers.
"""

from __future__ import annotations

from pathlib import Path

from tests.pascal_source import functions, strip_comments

_PCB = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


def _count_block() -> str:
    body = functions(strip_comments(_PCB.read_text(encoding="utf-8")))["PCB_GetFabStats"]
    start = body.index("NumCopper := 0;")
    return body[start:body.index("Inc(NumCopper);", start)]


def test_the_copper_layer_count_includes_internal_planes():
    block = _count_block()
    assert "eInternalPlane1" in block and "eInternalPlane16" in block


def test_the_copper_layer_count_still_includes_top_bottom_and_signal_layers():
    block = _count_block()
    for name in ("eTopLayer", "eBottomLayer", "eMidLayer1", "eMidLayer30"):
        assert name in block, name
