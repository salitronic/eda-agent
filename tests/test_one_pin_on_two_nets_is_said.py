# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Two parts under one designator are not read as one part.

The net reads merge the copies of a multi-part symbol by designator and pin.
Two different resistors both called R1 went the same way: the second one's
nets were dropped, and only repeats_skipped counted them. A pin that copies
name different nets for is now listed under each net and named in conflicts.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eda_agent.tools import project as project_tools

from tests.pascal_source import load

_PROJECT_PAS = Path(__file__).resolve().parents[1] / "scripts" / "altium" / "Project.pas"


@pytest.fixture(scope="module")
def units():
    return {k: " ".join(v.split()) for k, v in load(_PROJECT_PAS, minimum=10).items()}


def test_get_nets_lists_a_pin_once_per_net_it_is_on(units):
    body = units["Proj_GetNets"]
    first = body.index("If Pass = 1 Then")
    found = body.index("(NetsSeen.IndexOf(Key + '|' + NetName) < 0)", first)
    # Compared before this copy's own net is noted, or nothing ever differs.
    assert found < body.index("Named.Add(Key);", first)
    own_key = body.index("If Torn.IndexOf(Key) >= 0 Then If IsNamedNet(NetName) Then "
                         "Key := Key + '|' + NetName;")
    assert own_key < body.index("If (Listed.IndexOf(Key) >= 0)")
    assert "',\"conflicts\":[' + Conflicts + ']'" in body
    assert '","nets":[' in body and "(Pin.DM_PinNumber <> '')" in body
    assert "NetsSeen.Free;" in body and "Torn.Free;" in body


def test_connectivity_names_both_nets_of_such_a_pin(units):
    body = units["ConnectivityEntries"]
    assert "Else If Other <> Net Then" in body
    assert "',\"conflicts\":[' + Torn.Values[Desig] + ']'" in body
    assert "Torn.Free;" in body


class _Mcp:
    def __init__(self):
        self.tools = {}

    def tool(self, *a, **k):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


def _export(monkeypatch, tmp_path, conflicts):
    class Bridge:
        async def send_command_async(self, command, params=None, timeout=None):
            pins = [{"component": "R1", "pin": "1", "pin_name": "1", "net": n}
                    for n in ("GND", "VIN")]
            return {"pins": pins, "conflicts": conflicts}
    monkeypatch.setattr(project_tools, "get_bridge", lambda: Bridge())
    mcp = _Mcp()
    project_tools.register_project_tools(mcp)
    return asyncio.run(mcp.tools["proj_export_netlist"](output_path=str(tmp_path / "a.net")))


def test_the_netlist_file_says_which_designator_is_shared(monkeypatch, tmp_path):
    out = _export(monkeypatch, tmp_path, [{"component": "R1", "pin": "1", "nets": ["GND", "VIN"]}])
    assert out["conflicts"] == [{"component": "R1", "pin": "1", "nets": ["GND", "VIN"]}]
    assert out["note"].startswith("R1:")


def test_a_netlist_without_one_says_nothing(monkeypatch, tmp_path):
    assert not {"conflicts", "note"} & set(_export(monkeypatch, tmp_path, []))
