# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Defects found driving a live EasyEDA Pro session, pinned.

* tool_guide with a document kind and no task failed every time with
  "'str' object has no attribute 'get'".
* The netlist's version 2.0.0 shape was walked as if it were the flat one:
  8 parts and 20 pins came back as 8 "parts", 6 without a designator, and
  0 pins, so every pin audit passed having examined nothing.
* The schematic move tools passed x and y through in mils while the
  editor works in mils / 10, so a part sent to 2200 landed at 22000.
* A reason the editor side gave for a failure was replaced by _call's
  generic sentence whenever the reply also carried created: null.
"""

from __future__ import annotations

import asyncio

import pytest

from eda_agent.tools.easyeda import _netlist_parts, _sch_changes
from eda_agent.tools.folds import reach_of
from eda_agent.tools.guidance import guidance_for, with_reach


# ---- tool_guide briefing -------------------------------------------------

@pytest.mark.parametrize("kind", ["schematic", "board", "pcblib", "project"])
def test_a_briefing_survives_with_reach(kind):
    result = guidance_for("", kind, "easyeda", {}, server_backend="easyeda")
    out = with_reach(result, reach_of)
    assert out.get("ok") is True
    assert "briefing" in out


# ---- the netlist, both shapes --------------------------------------------

_V2 = {
    "version": "2.0.0",
    "projectId": "p",
    "components": {
        "gge1": {"props": {"Designator": "J1"},
                 "pinInfoMap": {"1": {"net": "VIN", "name": "1"},
                                "2": {"net": "GND", "name": "2"}}},
        "gge4": {"props": {"Designator": "U1"},
                 "pinInfoMap": {"1": {"net": "VIN"}, "4": {"net": ""}}},
    },
    "designRule": {"trackPhysics": {}},
    "netClass": {},
    "differentialPair": {},
}

_FLAT = {
    "gge1": {"props": {"Designator": "J1"}, "pins": {"1": "VIN", "2": "GND"}},
}


def test_the_v2_shape_yields_its_parts_and_pins():
    parts = _netlist_parts(_V2)
    assert sorted(parts) == ["gge1", "gge4"], (
        "top-level keys such as designRule must not be read as parts")
    assert parts["gge1"]["pins"] == {"1": "VIN", "2": "GND"}
    assert parts["gge4"]["pins"] == {"1": "VIN", "4": ""}


def test_the_flat_shape_still_reads():
    parts = _netlist_parts(_FLAT)
    assert parts["gge1"]["pins"] == {"1": "VIN", "2": "GND"}
    assert parts["gge1"]["props"]["Designator"] == "J1"


def test_anything_else_reads_as_no_parts():
    assert _netlist_parts(None) == {}
    assert _netlist_parts("text") == {}


class _Mcp:
    def __init__(self):
        self.tools: dict = {}

    def tool(self, *a, **k):
        def deco(fn):
            self.tools[fn.__name__] = fn
            return fn
        return deco


class _Bridge:
    """Answers each command from a table; records what was sent."""

    verified_live = False

    def __init__(self, answers):
        self.answers = answers
        self.sent: list[tuple[str, dict]] = []

    def verified_live_for(self, command):
        return False

    def send_editor_command(self, command, params=None, timeout=30.0):
        self.sent.append((command, dict(params or {})))
        return {"id": "x", "result": self.answers.get(command, {})}


def _tools(monkeypatch, answers):
    import eda_agent.bridge.easyeda_bridge as bridge_mod
    from eda_agent.tools.easyeda import register_easyeda_tools

    fake = _Bridge(answers)
    monkeypatch.setattr(bridge_mod, "get_easyeda_bridge", lambda: fake)
    mcp = _Mcp()
    register_easyeda_tools(mcp)
    return mcp.tools, fake


def test_schematic_pins_reads_the_v2_netlist(monkeypatch):
    tools, _ = _tools(monkeypatch, {"sch.netlist": {"netlist": _V2}})
    reply = asyncio.run(tools["easyeda_get_schematic_pins"]())
    assert reply["ok"] is True
    assert reply["pin_count"] == 4
    assert reply["parts_in_netlist"] == 2
    assert "parts_without_a_designator" not in reply
    assert [p["pin"] for p in reply["unconnected"]] == ["4"]


# ---- schematic moves are in mils -----------------------------------------

def test_x_and_y_are_converted_and_nothing_else():
    out = _sch_changes({"x": 2200, "y": 5750, "rotation": 90,
                        "designator": "J1", "mirror": True})
    assert out == {"x": 220.0, "y": 575.0, "rotation": 90,
                   "designator": "J1", "mirror": True}


def test_the_single_and_bulk_tools_send_editor_units(monkeypatch):
    tools, fake = _tools(monkeypatch, {
        "sch.set_component_properties": {"modified": {"x": 220}},
        "sch.modify_components": {"applied": 1, "of": 1, "results": []},
    })
    asyncio.run(tools["easyeda_set_schematic_component_properties"](
        "c1", {"x": 2200, "y": 5750}))
    asyncio.run(tools["easyeda_modify_schematic_components"](
        [{"primitive_id": "c1", "changes": {"x": 1000, "rotation": 270}}]))
    single = fake.sent[0][1]["changes"]
    bulk = fake.sent[1][1]["changes"][0]["changes"]
    assert single == {"x": 220.0, "y": 575.0}
    assert bulk == {"x": 100.0, "rotation": 270}


# ---- a handler's own reason reaches the caller ---------------------------

def test_a_handler_reason_is_not_replaced(monkeypatch):
    tools, _ = _tools(monkeypatch, {"sch.create_net_label": {
        "name": "VIN", "created": None, "on_wire": False, "ok": False,
        "reason": "no wire touches (170, 305)",
    }})
    reply = asyncio.run(tools["easyeda_create_net_label"]("VIN", 1700, 3050))
    assert reply["ok"] is False
    assert reply["reason"] == "no wire touches (170, 305)"
    assert reply["on_wire"] is False


def test_a_bare_null_create_still_fails_generically(monkeypatch):
    tools, _ = _tools(monkeypatch, {"sch.create_net_label": {
        "name": "VIN", "created": None}})
    reply = asyncio.run(tools["easyeda_create_net_label"]("VIN", 1700, 3050))
    assert reply["ok"] is False and "reported nothing created" in reply["reason"]


def test_ping_compares_every_runtime(monkeypatch):
    from eda_agent.tools import easyeda

    tools, bridge = _tools(monkeypatch, {"system.ping": {"build": "current"}})
    for expected, builds, matches in [
        ("current", ["current", "old", "current"], False),
        ("current", ["current", "current"], True),
        ("current", ["current", None], None),
        ("current", ["current", None, "old"], False),
        (None, ["current"], None),
        (None, ["current", "other"], False),
        ("current", [], None),
    ]:
        monkeypatch.setattr(easyeda, "_local_extension_build", lambda: expected)
        bridge.connected_builds = lambda: builds
        bridge.status = lambda: {"editors_connected": len(builds)}
        result = asyncio.run(tools["easyeda_ping"]())
        assert result["build_matches"] is (True if expected else None)
        assert result["connected_builds"] == builds
        assert result["all_builds_match"] is matches
        assert ("connected_build_warning" in result) == (matches is False)


def test_build_probe_preserves_active_editor(monkeypatch):
    import socket
    from eda_agent.bridge.easyeda_bridge import EasyEdaBridge

    bridge = EasyEdaBridge()
    active, peer = socket.socketpair()
    other, remote = socket.socketpair()
    with active, peer, other, remote:
        bridge._client = active
        bridge._conns = {active: {"ping_build": "current"}, other: {}}
        calls = []

        def answer(request_id, timeout, client):
            calls.append(client)
            return {"id": request_id, "result": {"build": "old"}}

        monkeypatch.setattr(bridge, "_await_reply", answer)
        assert bridge.connected_builds(timeout=0) == ["current", None]
        assert bridge.connected_builds() == ["current", "old"]
        assert bridge.connected_builds() == ["current", "old"]
        assert calls == [other]
        assert bridge._client is active
        assert not bridge._busy
        bridge._drop_client(other)
        assert bridge.connected_builds() == ["current"]
        assert active.fileno() >= 0


def test_silent_then_disconnected_peer_does_not_drop_active_editor():
    import socket
    from eda_agent.bridge.easyeda_bridge import EasyEdaBridge

    bridge = EasyEdaBridge()
    active, peer = socket.socketpair()
    other, remote = socket.socketpair()
    with active, peer, other, remote:
        bridge._client = active
        bridge._conns = {active: {"ping_build": "current"},
                         other: {"buffer": bytearray()}}
        assert bridge.connected_builds(timeout=0.1) == ["current", None]
        assert not bridge._busy
        remote.close()
        assert bridge.connected_builds() == ["current"]
        assert bridge._client is active
        assert active.fileno() >= 0
