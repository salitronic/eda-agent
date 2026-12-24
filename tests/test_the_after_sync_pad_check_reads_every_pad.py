# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The after-sync pad check reads every pad of the board.

On a board with 1169 schematic pins the check after Update PCB answered
pads_checked 500 and pins_without_pad_count 669: it read the board's pads
with pcb.get_pad_properties, which stopped at 500 pads without saying so,
and every pin whose pad was not among them was listed as having none. The
pad read now takes a limit and says truncated; the check asks for every
pad, and when pads were still left out it drops pins_without_pad rather
than name pads that exist.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import pcb
from eda_agent.tools.project import _after_sync, _pads_cut_short
from tests.pascal_source import functions, strip_comments

_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "PCB.pas"
PARTS = 400


class _Bridge:
    """A board of PARTS two-pin parts; ``cap`` pads returned at most."""

    def __init__(self, cap=None, says=True):
        self.cap, self.says, self.sent = cap, says, []

    async def send_command_async(self, command, params, **kwargs):
        self.sent.append((command, dict(params)))
        names = [f"R{i}" for i in range(1, PARTS + 1)]
        if command == "project.get_bom":
            return {"components": [{"designator": n, "footprint": "0603"} for n in names]}
        if command == "pcb.get_components":
            return {"components": [{"designator": n, "footprint": "0603"} for n in names]}
        if command == "pcb.get_differential_pairs":
            return {"pairs": []}
        if command == "project.get_connectivity_batch":
            return {"components": [{"designator": n, "pins": [
                {"pin_number": "1", "net": "A"}, {"pin_number": "2", "net": "B"}]}
                for n in names]}
        if command == "pcb.get_pad_properties":
            pads = [{"component": n, "name": p, "net": net}
                    for n in names for p, net in (("1", "A"), ("2", "B"))]
            cut = self.cap is not None and len(pads) > self.cap
            reply = {"pads": pads[:self.cap] if cut else pads}
            if self.says:
                reply["truncated"] = cut
            return reply
        raise AssertionError(command)


def test_the_check_asks_for_every_pad_and_is_complete():
    bridge = _Bridge()
    nets = asyncio.run(_after_sync(bridge, set()))["pad_nets"]
    asked = [p for c, p in bridge.sent if c == "pcb.get_pad_properties"]
    assert asked == [{"limit": "1000000", "nets_only": "true"}]
    assert nets["pads_checked"] == 2 * PARTS and nets["complete"] is True
    assert nets["pins_without_pad_count"] == 0


def test_pads_left_out_do_not_become_pins_without_a_pad():
    for says in (True, False):          # a script that says so, and an older one
        out = asyncio.run(_after_sync(_Bridge(cap=500, says=says), set()))
        nets = out["pad_nets"]
        assert nets["pads_truncated"] is True and nets["complete"] is False
        assert "pins_without_pad" not in nets and "pins_without_pad_count" not in nets
        assert "not all read" in nets["note"]
        assert "warning" not in out


def test_a_reply_says_when_it_was_cut_short():
    assert _pads_cut_short({"pads": [{}] * 500, "truncated": False}) is False
    assert _pads_cut_short({"pads": [{}] * 3, "truncated": True}) is True
    assert _pads_cut_short({"pads": [{}] * 500}) is True
    assert _pads_cut_short({"pads": [{}] * 499}) is False


def test_the_script_stops_at_the_limit_and_says_a_pad_was_left():
    body = functions(strip_comments(_PAS.read_text(encoding="utf-8")))["PCB_GetPadProperties"]
    assert "Limit := StrToIntDef(ExtractJsonValue(Params, 'limit'), 500);" in body
    assert "Count >= 500" not in body
    stop = body.index("If Count >= Limit Then")
    assert body.index("FilterDesig <> ''", body.index("While Pad <> Nil Do")) < stop
    assert stop < body.index("Truncated := True;") < body.index("If Not First Then")
    assert "',\"truncated\":' + BoolToJsonStr(Truncated)" in body


def test_the_tool_sends_a_limit_only_when_it_is_not_the_default(monkeypatch):
    sent = []

    class _B:
        async def send_command_async(self, command, params, **kwargs):
            sent.append((command, dict(params)))
            return {"pads": [], "count": 0, "truncated": False}

    monkeypatch.setattr(pcb, "get_bridge", lambda: _B())
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def deco(fn):
                tools[fn.__name__] = fn
                return fn
            return deco

    pcb.register_pcb_tools(_Mcp())
    call = tools["pcb_get_pad_properties"]
    asyncio.run(call(net="GND"))
    asyncio.run(call(net="GND", limit=5000))
    assert sent == [("pcb.get_pad_properties", {"net": "GND"}),
                    ("pcb.get_pad_properties", {"net": "GND", "limit": "5000"})]
    assert asyncio.run(call(limit=0))["ok"] is False and len(sent) == 2
