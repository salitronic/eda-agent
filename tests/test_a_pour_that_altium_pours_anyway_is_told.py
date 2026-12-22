# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A pour left unpoured says what has to follow, and an empty one is named.

Nine pours placed with pour=False on AD 23.3.1 each answered poured false.
The next pcb_get_polygons had all nine poured, two of them with 0 pieces,
their area filled by a later pour. pcb_repour_polygons with clean_first
gave each its copper. Neither reply said so.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import pcb


class _Bridge:
    def __init__(self, reply):
        self.reply, self.sent = reply, []

    async def send_command_async(self, command, params=None, **kwargs):
        self.sent.append(command)
        return dict(self.reply)


def _tools(monkeypatch, reply):
    bridge = _Bridge(reply)
    monkeypatch.setattr(pcb, "get_bridge", lambda: bridge)
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    pcb.register_pcb_tools(_Mcp())
    return tools, bridge


CALLS = [
    ("pcb_place_polygon", {"points": [[0, 0], [100, 0], [100, 100]]}),
    ("pcb_place_polygon_rect", {"x1": 0, "y1": 0, "x2": 100, "y2": 100}),
    ("pcb_place_polygon_board", {"net": "GND", "edge_clearance_mils": 0}),
]


@pytest.mark.parametrize("tool, args", CALLS)
def test_a_skipped_pour_names_the_repour_that_has_to_follow(monkeypatch, tool, args):
    tools, _ = _tools(monkeypatch, {"placed": True, "pour_skipped": True, "poured": False})
    out = asyncio.run(tools[tool](pour=False, **args))
    assert "clean_first=true" in out["next_step"] and "pcb_get_polygons" in out["next_step"]


@pytest.mark.parametrize("tool, args", CALLS)
def test_a_pour_made_now_has_no_next_step(monkeypatch, tool, args):
    tools, _ = _tools(monkeypatch, {"placed": True, "pour_skipped": False, "poured": True})
    assert "next_step" not in asyncio.run(tools[tool](**args))


def _row(index, **over):
    return {"index": index, "name": f"P{index}", "layer": "L3", "poured": True,
            "copper_pieces": 1, **over}


def test_a_poured_polygon_with_no_copper_is_named(monkeypatch):
    rows = [_row(0, copper_pieces=0), _row(1), _row(2, poured=False, copper_pieces=0),
            _row(3, name="", copper_pieces=0)]
    tools, bridge = _tools(monkeypatch, {"polygons": rows, "count": 4})
    out = asyncio.run(tools["pcb_get_polygons"]())
    assert out["warning"].startswith("2 poured polygon(s) hold no copper: P0 (index 0, L3), "
                                     "(no name) (index 3, L3)")
    assert bridge.sent == ["pcb.get_polygons"]          # no further read


def test_pours_with_copper_and_shelved_ones_have_no_warning(monkeypatch):
    rows = [_row(0), _row(1, poured=False, copper_pieces=0)]
    tools, _ = _tools(monkeypatch, {"polygons": rows, "count": 2})
    assert "warning" not in asyncio.run(tools["pcb_get_polygons"]())
