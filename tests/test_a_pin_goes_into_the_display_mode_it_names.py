# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A pin can be added to an alternate display mode of a symbol.

lib_set_symbol_parts adds an empty display mode and says to draw it with
lib_add_pins, but every pin went into the normal mode: the writer set
OwnerPartDisplayMode to 0, or to the mode the editor showed, which the
mode tool leaves at 0. A pin's ``display_mode`` now names the mode; a mode
the symbol does not have fails that pin before it is made.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import library
from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Library.pas"


def _body():
    return functions(strip_comments(_PAS.read_text(encoding="utf-8")))["Lib_AddPins"]


def test_the_mode_is_checked_before_the_pin_is_made():
    body = _body()
    read = body.index("ModeStr := GetBatchField(Op, 'display_mode');")
    refuse = body.index("(PinMode < 0) Or (PinMode >= ModeCount)")
    made = body.index("SchServer.SchObjectFactory(ePin, eCreate_Default)")
    assert read < refuse < made
    assert body.index("Continue;", refuse) < made
    assert "Component.DisplayModeCount" in body


def test_the_mode_is_written_after_the_part_and_only_when_named():
    body = _body()
    owner = body.index("SetOwnerPart(Pin, Component);")
    gate = body.index("If ModeStr <> '' Then", owner)
    write = body.index("Pin.OwnerPartDisplayMode := PinMode;")
    assert owner < gate < write < body.index("AddLibSymbolPrim(SchLib, Component, Pin)")
    assert "'display_mode_refused'" in body and "'display_mode_count'" in body


def test_the_payload_carries_the_mode_only_when_given():
    pins = [{"designator": "1", "name": "A", "display_mode": 1},
            {"designator": "2", "name": "B"}]
    payload, _ = library._pins_payload(pins)
    first, second = payload.split("~~")
    assert "display_mode=1" in first.split(";")
    assert "display_mode" not in second
    assert library._unread_pin_keys(pins) == ""


def test_a_mode_that_is_not_a_whole_number_is_refused_before_anything_is_sent():
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    library.register_library_tools(_Mcp())
    for bad in ("1", -1, 1.5, True):
        reply = asyncio.run(tools["lib_add_pins"](
            pins=[{"designator": "1", "name": "A", "display_mode": bad}]))
        assert reply["ok"] is False and "display_mode" in reply["reason"], bad
        assert reply["added"] == 0
