# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""sch_editor_options reads and sets the schematic grid colour, and the
sheet in front is redrawn after a write.

Measured on AD 26.12: ISch_Preferences.VisibleGridColor reads the colour
the preferences hold and takes a write that reads back at once, but an
open sheet keeps its old grid until it is redrawn; GraphicallyInvalidate
on the sheet draws it.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import generic
from tests.pascal_source import load

_GENERIC = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Generic.pas"


class _Bridge:
    def __init__(self, reply=None):
        self.sent = []
        self.reply = reply or {"success": True}

    async def send_command_async(self, command, params, **kwargs):
        self.sent.append((command, params))
        return dict(self.reply, options=dict(self.reply.get("options", {})))


def _tool(monkeypatch, reply=None):
    bridge = _Bridge(reply)
    monkeypatch.setattr(generic, "get_bridge", lambda: bridge)
    monkeypatch.setattr("eda_agent.tools.editor_options.get_bridge", lambda: bridge)
    captured = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                captured[fn.__name__] = fn
                return fn
            return deco

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    generic.register_generic_tools(_Mcp())
    return captured["sch_editor_options"], bridge


def _fns():
    return load(_GENERIC)


def test_grid_color_goes_to_altium_as_bgr(monkeypatch):
    tool, bridge = _tool(monkeypatch)
    asyncio.run(tool(grid_color="#FF8000"))
    command, params = bridge.sent[0]
    assert command == "generic.sch_editor_options"
    # red FF, green 80, blue 00 packed blue-green-red
    assert params["set"] == "VisibleGridColor=33023"
    assert "VisibleGridColor" in params["names"].split(",")


def test_grid_color_is_read_back_as_hex_with_the_number_beside(monkeypatch):
    tool, _ = _tool(monkeypatch, {"success": True, "options": {"VisibleGridColor": 12305352}})
    result = asyncio.run(tool())
    assert result["options"]["grid_color"] == "#C8C3BB"
    assert result["options"]["grid_color_bgr"] == 12305352


def test_a_malformed_or_empty_grid_color_sends_no_write(monkeypatch):
    for bad in ("#12345", "FF80001", "#GG8000", "red"):
        tool, bridge = _tool(monkeypatch)
        result = asyncio.run(tool(grid_color=bad))
        assert result["ok"] is False and bridge.sent == [], bad
    tool, bridge = _tool(monkeypatch)
    asyncio.run(tool(grid_color="  "))
    assert "set" not in bridge.sent[0][1]


def test_pascal_offers_the_grid_color_as_a_whole_number():
    fns = _fns()
    kind = fns["SchOptionKind"]
    numbers = kind[kind.index("Else If (Name = 'HotSpotGridDistance')"):kind.index("Then Result := 'i'")]
    assert "(Name = 'VisibleGridColor')" in numbers
    assert "Result := IntToStr(Prefs.VisibleGridColor)" in fns["SchOptionGet"]
    assert "Prefs.VisibleGridColor := N" in fns["SchOptionSet"]


def test_pascal_refuses_a_grid_color_past_ffffff():
    body = _fns()["SchOptionSet"]
    guard = body.index("(Name = 'VisibleGridColor') And (N > 16777215) Then Exit;")
    assert guard < body.index("Prefs.VisibleGridColor := N")


def test_the_sheet_in_front_is_redrawn_after_a_write():
    body = _fns()["Gen_SchEditorOptions"]
    redraw = body.index("SchDoc.GraphicallyInvalidate;")
    assert body.index("If Changed Then") < redraw
    assert body.index("SchServer.GetCurrentSchDocument") < redraw
    assert body.index("Redrawn := True;") > redraw
    assert "JsonBool('redrawn', Redrawn)" in body
