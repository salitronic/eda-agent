# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Pad shapes per layer, class members, and keys a track list does not take."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from eda_agent.tools import library, pcb
from tests.pascal_source import strip_comments

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def keep(fn):
            self.tools[fn.__name__] = fn
            return fn
        return keep


class _Bridge:
    def __init__(self):
        self.sent = []

    async def send_command_async(self, command, params=None, **_):
        self.sent.append((command, dict(params or {})))
        return {"placed": 1}


@pytest.fixture
def rig(monkeypatch):
    bridge, mcp = _Bridge(), _Mcp()
    monkeypatch.setattr(pcb, "get_bridge", lambda: bridge)
    monkeypatch.setattr(library, "get_bridge", lambda: bridge)
    pcb.register_pcb_tools(mcp)
    library.register_library_tools(mcp)
    return bridge, lambda tool, **k: asyncio.run(mcp.tools[tool](**k))


def _track(**extra):
    return {"x1": 0, "y1": 0, "x2": 500, "y2": 0, **extra}


@pytest.mark.parametrize("key", ["net", "net_name"])
def test_a_track_takes_its_net_under_either_name(rig, key):
    bridge, call = rig
    call("pcb_place_tracks", tracks=[_track(**{key: "VCC"})])
    assert any("VCC" in str(p) for _, p in bridge.sent)


@pytest.mark.parametrize("track", [_track(nett="VCC"), _track(net="A", net_name="B")])
def test_a_track_key_that_is_not_read_places_nothing(rig, track):
    bridge, call = rig
    out = call("pcb_place_tracks", tracks=[_track(), track])
    assert out["error"] == "BAD_TRACK" and "tracks[1]" in out["reason"]
    assert not bridge.sent


def test_members_leave_a_class_and_a_class_goes(rig):
    bridge, call = rig
    call("pcb_remove_from_class", name="P", members=["A", "B"])
    call("pcb_delete_class", name="C", kind="component")
    assert bridge.sent == [
        ("pcb.reduce_class", {"name": "P", "kind": "net", "members": "A,B"}),
        ("pcb.reduce_class", {"name": "C", "kind": "component", "delete": "true"})]


@pytest.mark.parametrize("args", [
    {"name": "P", "members": []}, {"name": "", "members": "A"},
    {"name": "P", "members": ["A,B"]}, {"name": "P", "members": "A", "kind": "layer"}])
def test_an_unusable_class_request_is_not_sent(rig, args):
    bridge, call = rig
    assert call("pcb_remove_from_class", **args)["ok"] is False
    assert not bridge.sent


def test_the_bottom_shape_reaches_the_script(rig):
    bridge, call = rig
    call("lib_set_pad_properties", footprint_name="F", pad_name="1",
         shape="rectangular", bottom_shape="round")
    command, params = bridge.sent[-1]
    assert command == "library.set_pad_properties"
    assert (params["shape"], params["bottom_shape"]) == ("rectangular", "round")


def test_a_plain_shape_is_written_on_every_layer():
    code = strip_comments((SCRIPTS / "Library.pas").read_text(encoding="utf-8"))
    body = code[code.index("Function SetPadPlainShape"):]
    body = body[:body.index("\nEnd;")]
    for member in ("TopShape", "MidShape", "BotShape"):
        assert f"Pad.{member} := Wanted" in body and f"Pad.{member} = Wanted" in body
    for unit in ("Library.pas", "RowsPadVia.pas"):
        text = strip_comments((SCRIPTS / unit).read_text(encoding="utf-8"))
        assert "SetPadPlainShape(Pad, Shape)" in text, unit


def test_removed_pad_layers_is_read_and_written():
    code = strip_comments((SCRIPTS / "PCBGeneric.pas").read_text(encoding="utf-8"))
    for routine, needs in (("PCBGetExtra", "PCBRemovedPadLayers(Obj)"),
                           ("PCBSetExtra", "PCBSetRemovedPadLayers(Obj, Value)")):
        start = re.search(rf"(?m)^Function {routine}\b", code).start()
        assert needs in code[start:code.index("\nEnd;", start)], routine
