# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_import_placement puts a part on the side it was told.

side="BottomLayer", the word other replies use, was sent as TopLayer: a part
on the bottom was flipped to the top, and the read-back, made against the same
wrong layer, agreed. An unknown word meant top as well.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import pcb as pcb_tools


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


@pytest.fixture
def place(monkeypatch):
    sent = []

    class Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            sent.append((command, params))
            return {"applied": 1}

    monkeypatch.setattr(pcb_tools, "get_bridge", lambda: Bridge())
    mcp = _Mcp()
    pcb_tools.register_pcb_tools(mcp)

    def call(**entry):
        out = asyncio.run(mcp.tools["pcb_import_placement"]([{"designator": "U1", **entry}]))
        return out, sent
    return call


@pytest.mark.parametrize("word, layer", [
    ("bottom", "BottomLayer"), ("BottomLayer", "BottomLayer"), ("Bottom Layer", "BottomLayer"),
    ("bottom side", "BottomLayer"), ("bottom_layer", "BottomLayer"), ("B", "BottomLayer"),
    ("top", "TopLayer"), ("TopLayer", "TopLayer"), ("Top Layer", "TopLayer"), ("t", "TopLayer")])
def test_each_way_to_name_a_side(place, word, layer):
    _, sent = place(side=word)
    assert sent[0][1]["placements"] == f"U1,,,,{layer}"


@pytest.mark.parametrize("word", ["back", "Mid-Layer 1", "layer"])
def test_any_other_word_is_refused_and_nothing_is_sent(place, word):
    out, sent = place(side=word)
    assert "U1" in out["error"] and out["applied"] == 0
    assert sent == []


def test_an_empty_side_leaves_the_part_on_its_side(place):
    _, sent = place(side="", x=5)
    assert sent[0][1]["placements"] == "U1,5,,,"


def test_the_layer_still_wins_over_the_side(place):
    _, sent = place(side="top", layer="BottomLayer")
    assert sent[0][1]["placements"].endswith(",BottomLayer")
