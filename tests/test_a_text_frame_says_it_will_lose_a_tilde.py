# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""sch_place_text_frame says when its text holds a tilde Altium will drop.

A frame placed with "within ~10 mm" printed and read back whole. After
the sheet was saved, closed and opened it read "within 10 mm", and so it
printed. Measured on AD 23.3.1, script 2026.12.02.1, with four frames:
"a ~~ b", "c ~1 d", "~10 and 5~ end~" and a two-line text. The saved
file held each tilde doubled ("~~~~", "~~1", "~~10 and 5~~ end~~") and
the line break as "~1"; after the load every tilde was gone ("a  b",
"c 1 d", "10 and 5 end") and the line break was kept. The save and the
load are Altium's own, so the tool cannot keep the tilde: it says so.
"""
from __future__ import annotations

import asyncio

from eda_agent.tools import generic


class _Bridge:
    def __init__(self, reply):
        self.reply = reply

    async def send_command_async(self, command, params=None, **kwargs):
        self.text = (params or {}).get("text")
        return self.reply


def _place(monkeypatch, text, reply=None):
    bridge = _Bridge({"placed": True} if reply is None else reply)
    monkeypatch.setattr(generic, "get_bridge", lambda: bridge)
    tools = {}

    class _Mcp:
        def tool(self, *a, **k):
            def keep(fn):
                tools[fn.__name__] = fn
                return fn
            return keep

        def __getattr__(self, name):
            return lambda *a, **k: (lambda fn: fn)

    generic.register_generic_tools(_Mcp())
    out = asyncio.run(tools["sch_place_text_frame"](
        x1=0, y1=0, x2=1000, y2=500, text=text))
    return out, bridge


def test_a_tilde_is_said_in_the_reply(monkeypatch):
    out, bridge = _place(monkeypatch, "within ~10 mm")
    assert out["placed"] is True
    assert "'~'" in out["tilde"] and "loaded" in out["tilde"]
    assert "AD 23.3.1" in out["tilde"] and "AD 26.12 keeps it" in out["tilde"]
    assert bridge.text == "within ~10 mm"       # sent as written, not changed


def test_a_text_without_one_says_nothing(monkeypatch):
    out, _ = _place(monkeypatch, "within 10 mm\nof the connector")
    assert "tilde" not in out


def test_a_reply_that_is_not_a_dict_is_passed_through(monkeypatch):
    out, _ = _place(monkeypatch, "~", reply="odd")
    assert out == "odd"
