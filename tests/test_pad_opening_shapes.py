# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A pad's own shape on its mask and paste layers.

A pad can hold a shape of its own on a mask or paste layer. Altium then draws
that shape instead of the copper grown by the expansion, so no expansion value
changes the opening. Measured on Altium 26.11: a fresh pad reads eNoShape on
all four layers, a written shape reads back and survives a save and reopen,
and eNoShape written over it does too. The pad reads name each opening, and
lib_set_pad_properties mask_shape / paste_shape = "expansion" remove the shape.
"""

from __future__ import annotations

import asyncio

from tests.test_library_vias_and_flags import _lib, _tools


def test_both_pad_reads_name_the_four_openings():
    helper = _lib("PadOpeningShapesJson")
    for layer in ("eTopSolder", "eBottomSolder", "eTopPaste", "eBottomPaste"):
        assert f"PadOpeningShapeName(Pad, {layer})" in helper
    assert "PadOpeningShapesJson(Pad)" in _lib("Lib_GetPadGeometry")
    assert "PadOpeningShapesJson(Pad)" in _lib("PadEditJson")


def test_no_shape_of_its_own_reads_as_expansion():
    body = _lib("PadOpeningShapeName")
    assert "S = eNoShape Then Result := 'expansion'" in body


def test_the_reset_writes_no_shape_on_both_sides_and_reads_it_back():
    body = _lib("ApplyPadEdit")
    for side in ("Solder", "Paste"):
        for layer in (f"eTop{side}", f"eBottom{side}"):
            write = body.index(f"Pad.SetState_StackShapeOnLayer({layer}, eNoShape)")
            assert body.index(f"Pad.StackShapeOnLayer[{layer}] <> eNoShape", write) > write


def test_the_reset_runs_before_any_expansion_value():
    body = _lib("ApplyPadEdit")
    reset = body.index("Pad.SetState_StackShapeOnLayer(eTopSolder, eNoShape)")
    assert reset < body.index("Cache.SolderMaskExpansion :=")
    assert reset < body.index("Cache.PasteMaskExpansion :=")


def test_the_bridge_refuses_a_shape_other_than_expansion():
    body = _lib("PadEditProblem")
    assert "'mask_shape'" in body and "'paste_shape'" in body
    assert "<> 'expansion'" in body


def test_the_tool_sends_the_reset(monkeypatch):
    tools, sent = _tools(monkeypatch)
    asyncio.run(tools["lib_set_pad_properties"]("FP", "1", mask_shape="expansion"))
    assert sent[-1][1]["mask_shape"] == "expansion"
    assert "paste_shape" not in sent[-1][1]
    asyncio.run(tools["lib_set_pad_properties"]("FP", "1", paste_shape="expansion"))
    assert sent[-1][1]["paste_shape"] == "expansion"


def test_the_tool_refuses_another_shape_before_sending(monkeypatch):
    tools, sent = _tools(monkeypatch)
    reply = asyncio.run(tools["lib_set_pad_properties"](
        "FP", "1", mask_shape="rectangular"))
    assert reply["success"] is False and "expansion" in reply["error"]
    assert not sent


def test_rows_by_id_carry_the_reset(monkeypatch):
    tools, sent = _tools(monkeypatch)
    asyncio.run(tools["lib_set_pad_geometry"](
        "FP", [{"id": "123", "mask_shape": "expansion", "paste_shape": "expansion"}]))
    assert "mask_shape=expansion" in sent[-1][1]["rows"]
    assert "paste_shape=expansion" in sent[-1][1]["rows"]
