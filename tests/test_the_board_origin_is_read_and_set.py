# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_board_options reads the board's origin and sets it.

Positions most board tools read and take are from the board's origin
(Edit > Origin > Set), and nothing set it: a board whose outline was
copied in absolute coordinates could not be given its lower-left corner
as the origin. origin_x and origin_y, both or neither, are the origin as
an absolute position; the handler writes them, reads them back and names
one that did not take. A library is refused: a footprint has its own
reference point.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eda_agent import lengths
from eda_agent.tools import pcb
from eda_agent.tools.guidance import guidance_for
from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"


class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params, **kwargs):
        self.sent.append((command, dict(params)))
        return {"origin_x": 0, "origin_y": 0}


@pytest.fixture
def tool(monkeypatch):
    bridge = _Bridge()
    monkeypatch.setattr(pcb, "get_bridge", lambda: bridge)
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

    pcb.register_pcb_tools(_Mcp())
    return captured["pcb_board_options"], bridge


def test_both_coordinates_are_sent(tool):
    call, bridge = tool
    asyncio.run(call(origin_x=1000, origin_y=2500.5))
    assert bridge.sent == [("pcb.board_options",
                            {"origin_x": "1000.0", "origin_y": "2500.5"})]


def test_a_read_sends_nothing_to_set(tool):
    call, bridge = tool
    asyncio.run(call())
    assert bridge.sent == [("pcb.board_options", {})]


@pytest.mark.parametrize("given", [
    {"origin_x": 100}, {"origin_y": 100}, {"origin_x": "100", "origin_y": 0},
    {"origin_x": True, "origin_y": 0}, {"origin_x": float("nan"), "origin_y": 0}])
def test_one_coordinate_or_a_value_that_is_no_number_is_refused(tool, given):
    call, bridge = tool
    reply = asyncio.run(call(**given))
    assert reply["ok"] is False and "origin_x and origin_y" in reply["reason"]
    assert bridge.sent == []


def test_the_names_are_lengths_so_a_mm_session_is_converted():
    assert {"origin_x", "origin_y"} <= lengths.LENGTH_KEYS


def test_the_handler_writes_reads_back_and_refuses_a_library():
    body = functions(strip_comments(_PAS.read_text(encoding="utf-8")))["PCB_BoardOptions"]
    refuse = body.index("If IsLib And (OxStr <> '') Then")
    write = body.index("Board.XOrigin := WantX;")
    assert refuse < write < body.index("Board.YOrigin := WantY;")
    assert "If Board.XOrigin <> WantX Then NotApplied := NotApplied + '\"origin_x\",';" in body
    assert "If Board.YOrigin <> WantY Then NotApplied := NotApplied + '\"origin_y\",';" in body
    assert "(Not IsFloatStr(OxStr)) Or (Not IsFloatStr(OyStr))" in body
    assert "JsonRaw('origin_x', FloatToJsonStr(CoordToMilsF(Board.XOrigin)))" in body
    assert "JsonRaw('origin_x', 'null')" in body


def test_the_guide_names_the_tool_for_the_task():
    reply = guidance_for("set the board origin to a point on a PcbDoc", backend="altium")
    assert any("pcb_board_options" in r["use"] and "origin" in r["task"].lower()
               for r in reply["recipes"])
