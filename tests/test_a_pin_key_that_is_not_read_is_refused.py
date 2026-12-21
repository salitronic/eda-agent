# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""lib_add_pins refuses a pin key it does not read.

SEEN on AD 23.3.1: five pins given ``orientation`` 90 and 270 were answered
"added 5" and all read back pointing right. The key is ``rotation``; the one
given was dropped without a word.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools import library as lib


@pytest.fixture
def add(monkeypatch):
    sent = []

    class _Bridge:
        async def send_command_async(self, command, params=None, **kw):
            sent.append((command, dict(params or {})))
            return {"added": 1, "failed": 0, "total": 1}

    tools = {}

    class _Capture:
        def tool(self, *a, **k):
            return lambda fn: tools.setdefault(fn.__name__, fn)

    lib.register_library_tools(_Capture())
    monkeypatch.setattr(lib, "get_bridge", lambda: _Bridge())
    monkeypatch.setattr(lib, "_NEW_SYMBOL", [])
    return lambda pins: asyncio.run(tools["lib_add_pins"](pins=pins)), sent


def test_orientation_is_refused_and_sent_to_rotation(add):
    call, sent = add
    out = call([{"designator": "1", "name": "S"},
                {"designator": "2", "name": "S", "orientation": 90}])
    assert out["ok"] is False and out["added"] == 0 and out["total"] == 2
    assert "pins[1] (2)" in out["reason"] and "rotation, in degrees" in out["reason"]
    assert not sent


def test_any_other_key_is_named_with_the_ones_it_takes(add):
    call, sent = add
    out = call([{"designator": "1", "name": "A", "electrical": "input"}])
    assert "no key electrical." in out["reason"] and "electrical_type" in out["reason"]
    assert "in degrees" not in out["reason"] and not sent


def test_every_key_it_documents_is_taken(add):
    call, sent = add
    pin = dict(designator="1", name="A", x=0, y=0, length=200, rotation=180,
               electrical_type="input", hidden=False, owner_part_id=1,
               symbol_outer_edge="dot", symbol_inner_edge="clock",
               show_name=True, show_designator=True, display_mode=0)
    assert set(pin) == lib._PIN_KEYS
    call([pin])
    assert sent and "rotation=180" in sent[0][1]["pins"]


def test_the_keys_are_the_ones_the_payload_reads():
    import inspect
    import re
    source = inspect.getsource(lib._pins_payload)
    read = set(re.findall(r'p\.get\("(\w+)"|p\.get\(\x27(\w+)\x27', source))
    named = {a or b for a, b in read}
    assert named <= lib._PIN_KEYS
    assert {"rotation", "electrical_type", "owner_part_id"} <= named
